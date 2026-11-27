from __future__ import annotations

import json
import math
import random
from dataclasses import replace
from pathlib import Path

import pytest

from evo_racer.evolution import (
    NETWORK_HIDDEN_COUNT,
    NETWORK_INPUT_COUNT,
    NETWORK_OUTPUT_COUNT,
    NETWORK_PARAMETER_COUNT,
    CandidateEvaluation,
    FeedForwardController,
    FeedForwardNetwork,
    FitnessEvaluator,
    FixedCandidate,
    FixedGA,
    FixedGAConfig,
    FixedGenome,
    GenerationReport,
    ScoredCandidate,
    VehicleGenome,
    controller_features,
    episode_fitness,
)
from evo_racer.simulation import (
    SENSOR_RANGE,
    Controller,
    Observation,
    RandomNetworkBaseline,
    TrackGeometry,
    VehicleSetup,
    VehicleState,
    episode_step_limit,
    evaluate_episode,
)
from preset_tracks import preset_geometry

CONTRACT_PATH = Path(__file__).parents[2] / "contracts" / "fixed-ga.json"


def _drive(
    geometry: TrackGeometry, controller: Controller, setup: VehicleSetup, max_seconds: float
) -> CandidateEvaluation:
    """Score one drive the way RunSession does: physics episode, then fitness."""
    episode = evaluate_episode(
        geometry, controller, setup, max_seconds=max_seconds, selected_car_id="test-car"
    )
    return episode_fitness(episode, episode_step_limit(max_seconds))


def _landscape_evaluator(candidate: FixedCandidate) -> CandidateEvaluation:
    selected_parameters = candidate.genome.network.parameters[:12]
    distance = sum((value - 0.35) ** 2 for value in selected_parameters)
    vehicle_distance = sum(
        (value + 0.2) ** 2 for value in candidate.genome.vehicle.performance_logits
    )
    fitness = 1000.0 - distance - vehicle_distance
    return CandidateEvaluation(
        fitness=fitness,
        progress_fraction=max(0.0, min(1.0, fitness / 1000.0)),
        finished=False,
        collision_count=0,
        steps=1,
    )


def _run(
    config: FixedGAConfig, seed: int, generations: int, evaluator: FitnessEvaluator
) -> list[GenerationReport]:
    ga = FixedGA(config, seed)
    reports = [ga.evaluate(evaluator)]
    for _ in range(generations - 1):
        ga.advance(reports[-1])
        reports.append(ga.evaluate(evaluator))
    return reports


def test_feed_forward_network_has_bounded_controls() -> None:
    network = FeedForwardNetwork(tuple(0.01 * index for index in range(NETWORK_PARAMETER_COUNT)))
    controller = FeedForwardController(network, "fixture")
    geometry = preset_geometry("easy-oval")
    baseline = evaluate_episode(
        geometry,
        RandomNetworkBaseline(3),
        max_seconds=0.5,
    )
    telemetry = baseline.telemetry[0]
    observation = geometry.project((telemetry.state.x, telemetry.state.y))
    controls = network.activate(
        (
            telemetry.state.forward_speed / 40.0,
            telemetry.state.lateral_speed / 10.0,
            0.0,
            *(distance / 36.0 for distance in telemetry.sensor_distances),
        )
    )

    assert controller.parameters == network.parameters
    assert -1.0 <= controls.steering <= 1.0
    assert 0.0 <= controls.throttle <= 1.0
    assert 0.0 <= controls.brake <= 1.0
    assert math.isfinite(observation.path_distance)


def test_vehicle_genome_enforces_budget_and_full_bias_domain() -> None:
    rear = VehicleGenome((5.0, -5.0, -5.0, -5.0, -5.0), 0.0, 0.0)
    front = VehicleGenome((-5.0, 5.0, -5.0, -5.0, -5.0), 1.0, 1.0)

    assert sum(rear.allocations) == pytest.approx(1.0)
    assert sum(front.allocations) == pytest.approx(1.0)
    assert rear.to_setup().max_speed > front.to_setup().max_speed
    assert rear.to_setup().front_brake_bias == 0.0
    assert rear.to_setup().front_drive_bias == 0.0
    assert front.to_setup().front_brake_bias == 1.0
    assert front.to_setup().front_drive_bias == 1.0


def test_fixed_seed_reproduces_population_and_result_sequence() -> None:
    config = FixedGAConfig(population_size=10, elite_count=2)
    first = FixedGA(config, seed=20260729)
    second = FixedGA(config, seed=20260729)

    assert first.population == second.population

    first_run = _run(config, 20260729, 5, _landscape_evaluator)
    second_run = _run(config, 20260729, 5, _landscape_evaluator)

    assert [report.to_payload() for report in first_run] == [
        report.to_payload() for report in second_run
    ]


def test_elites_remain_byte_for_byte_unchanged() -> None:
    config = FixedGAConfig(population_size=8, elite_count=2, mutation_rate=1.0)
    ga = FixedGA(config, seed=17)
    report = ga.evaluate(_landscape_evaluator)
    ranked = sorted(
        report.results,
        key=lambda scored: (-scored.evaluation.fitness, scored.candidate.candidate_id),
    )
    elite_genomes = tuple(scored.candidate.genome for scored in ranked[:2])

    ga.advance(report)

    assert tuple(candidate.genome for candidate in ga.population[:2]) == elite_genomes


def test_fitness_terms_add_up_exactly() -> None:
    """Pin each term of the fitness formula documented in docs/experiments/physics-v2.md."""
    baseline = evaluate_episode(
        preset_geometry("easy-oval"), RandomNetworkBaseline(0), max_seconds=0.5
    )
    crashed_halfway = replace(
        baseline, finished=False, steps=200, progress_fraction=0.5, collision_count=2
    )
    # A quarter of the time limit, not half: at half, steps/limit and its complement are equal
    # and an inverted time bonus would go unnoticed.
    finished_in_quarter_time = replace(
        baseline, finished=True, steps=150, progress_fraction=1.0, collision_count=0
    )
    finished_late = replace(finished_in_quarter_time, steps=450)

    # 1200 x progress - 75 per collision; no time bonus without a finish.
    assert episode_fitness(crashed_halfway, 600).fitness == pytest.approx(600.0 - 150.0)
    # 1200 + 1000 for the finish + 300 x the unused share of the time limit.
    assert episode_fitness(finished_in_quarter_time, 600).fitness == pytest.approx(
        1200.0 + 1000.0 + 225.0
    )
    assert (
        episode_fitness(finished_in_quarter_time, 600).fitness
        > episode_fitness(finished_late, 600).fitness
    )


def test_controller_features_keep_their_scale_and_sign() -> None:
    """Saved champions were trained on these inputs; changing them breaks every saved run."""
    state = VehicleState(0.0, 0.0, 0.0, forward_speed=20.0, lateral_speed=-5.0)
    observation = Observation(
        state=state,
        progress_distance=0.0,
        progress_fraction=0.0,
        heading_error=math.pi / 4,
        sensor_distances=(SENSOR_RANGE,) * 3 + (SENSOR_RANGE / 2,) + (0.0,) * 3,
    )

    assert controller_features(observation) == pytest.approx(
        (0.5, -0.5, 0.25, 1.0, 1.0, 1.0, 0.5, 0.0, 0.0, 0.0)
    )


def test_fitness_does_not_reward_survival_speed_or_collision() -> None:
    baseline = evaluate_episode(
        preset_geometry("easy-oval"),
        RandomNetworkBaseline(0),
        max_seconds=0.5,
    )
    short_idle = replace(
        baseline,
        finished=False,
        steps=1,
        progress_fraction=0.0,
        collision_count=0,
    )
    long_idle = replace(
        baseline,
        finished=False,
        steps=600,
        progress_fraction=0.0,
        collision_count=0,
    )
    collision = replace(long_idle, collision_count=1)
    finished = replace(
        baseline,
        finished=True,
        steps=300,
        progress_fraction=1.0,
        collision_count=0,
    )

    assert episode_fitness(short_idle, 600).fitness == 0.0
    assert episode_fitness(long_idle, 600).fitness == 0.0
    assert episode_fitness(collision, 600).fitness < 0.0
    assert episode_fitness(finished, 600).fitness > 2200.0


def test_controlled_training_improves_median_and_beats_random_same_vehicle() -> None:
    geometry = preset_geometry("easy-oval")
    max_seconds = 6.0
    reports = _run(
        FixedGAConfig(
            population_size=12,
            elite_count=2,
            tournament_size=3,
            mutation_rate=0.16,
            network_mutation_scale=0.45,
        ),
        seed=91,
        generations=7,
        evaluator=lambda candidate: _drive(
            geometry, candidate.controller, candidate.setup, max_seconds
        ),
    )
    champion = min(
        (scored for report in reports for scored in report.results),
        key=lambda scored: (-scored.evaluation.fitness, scored.candidate.candidate_id),
    )
    random_result = _drive(
        geometry, RandomNetworkBaseline(0), champion.candidate.setup, max_seconds
    )

    assert reports[-1].median_fitness > reports[0].median_fitness
    assert champion.evaluation.fitness > random_result.fitness
    assert champion.evaluation.progress_fraction > random_result.progress_fraction


def test_shared_fixed_ga_fixture_round_trips_in_python() -> None:
    fixture: object = json.loads(CONTRACT_PATH.read_text(encoding="utf-8"))
    assert isinstance(fixture, dict)
    network_payload = fixture["network"]
    assert isinstance(network_payload, dict)
    network = FeedForwardNetwork(tuple(network_payload["parameters"]))
    vehicle_payload = fixture["vehicleGenes"]
    assert isinstance(vehicle_payload, dict)
    logits = vehicle_payload["performanceLogits"]
    assert isinstance(logits, list)
    genome = FixedGenome(
        network=network,
        vehicle=VehicleGenome(
            performance_logits=tuple(float(value) for value in logits),
            front_brake_bias=float(vehicle_payload["frontBrakeBias"]),
            front_drive_bias=float(vehicle_payload["frontDriveBias"]),
        ),
    )
    candidate = FixedCandidate("fixture-candidate", 0, genome)
    scored = ScoredCandidate(
        candidate,
        CandidateEvaluation(
            fitness=10.0,
            progress_fraction=0.01,
            finished=False,
            collision_count=0,
            steps=60,
        ),
    )

    assert genome.to_payload() == fixture
    assert scored.candidate.controller.parameters == network.parameters


def _reference_layer_values(
    parameters: tuple[float, ...], features: tuple[float, ...]
) -> tuple[tuple[float, ...], tuple[float, ...]]:
    """The generator-expression form the map-based network replaced."""
    hidden_weight_count = NETWORK_INPUT_COUNT * NETWORK_HIDDEN_COUNT
    output_offset = hidden_weight_count + NETWORK_HIDDEN_COUNT
    output_weight_count = NETWORK_HIDDEN_COUNT * NETWORK_OUTPUT_COUNT
    hidden = []
    for hidden_index in range(NETWORK_HIDDEN_COUNT):
        total = parameters[hidden_weight_count + hidden_index]
        total += sum(
            feature * parameters[hidden_index * NETWORK_INPUT_COUNT + input_index]
            for input_index, feature in enumerate(features)
        )
        hidden.append(math.tanh(total))
    outputs = []
    for output_index in range(NETWORK_OUTPUT_COUNT):
        total = parameters[output_offset + output_weight_count + output_index]
        total += sum(
            value * parameters[output_offset + output_index * NETWORK_HIDDEN_COUNT + hidden_index]
            for hidden_index, value in enumerate(hidden)
        )
        outputs.append(total)
    return tuple(hidden), tuple(outputs)


def test_network_layers_equal_the_reference_bit_for_bit() -> None:
    generator = random.Random(4242)
    for _ in range(200):
        network = FeedForwardNetwork(
            tuple(generator.uniform(-5.0, 5.0) for _ in range(NETWORK_PARAMETER_COUNT))
        )
        for _ in range(20):
            features = tuple(generator.uniform(-1.0, 1.0) for _ in range(NETWORK_INPUT_COUNT))
            assert network.layer_values(features) == _reference_layer_values(
                network.parameters, features
            )
