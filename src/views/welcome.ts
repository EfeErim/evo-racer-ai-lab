import type {
  PresetGeometryState,
  RunLibraryAction,
  RunLibraryState,
} from "../app-store";
import { escapeHtml } from "../html";
import { TRACK_PRESETS, TRAINING_PRESETS } from "../onboarding";
import { renderTrackSvg, trackLengthMeters } from "../track-renderer";

const STATUS_LABELS: Record<string, string> = {
  running: "Interrupted",
  paused: "Paused",
  stopped: "Stopped",
  completed: "Completed",
};

type ReadyLibrary = Extract<RunLibraryState, { status: "ready" }>;
type SavedRun = ReadyLibrary["value"]["runs"][number];

function retryNotice(message: string): string {
  return `
    <div class="notice is-error" role="alert">
      <p>${escapeHtml(message)}</p>
      <button class="button secondary compact" type="button" data-action="retry-run-library">Retry saved runs</button>
    </div>
  `;
}

function runActionButton(
  run: SavedRun,
  pending: ReadyLibrary["pending"],
  action: RunLibraryAction,
  label: string,
  busyLabel: string,
): string {
  const tone = action === "delete" ? "danger" : "secondary";
  const busy = pending?.action === action && pending.runId === run.runId;
  return `<button class="button ${tone} compact" type="button" data-run-action="${action}" data-run-id="${escapeHtml(run.runId)}" ${pending === undefined ? "" : "disabled"}>${busy ? busyLabel : label}</button>`;
}

function savedRunRow(run: SavedRun, pending: ReadyLibrary["pending"]): string {
  const primary = run.resumable
    ? runActionButton(run, pending, "resume", "Resume", "Restoring…")
    : run.championFitness !== null
      ? runActionButton(run, pending, "open", "Open results", "Opening…")
      : `<button class="button secondary compact" type="button" disabled>No results</button>`;
  return `
    <tr>
      <th scope="row">${escapeHtml(run.trackName)}</th>
      <td>${String(run.generation)} of ${String(run.totalGenerations)}</td>
      <td>${escapeHtml(STATUS_LABELS[run.status] ?? run.status)}</td>
      <td class="data-id">${escapeHtml(run.runId.slice(0, 18))}</td>
      <td>
        <div class="library-actions">
          ${primary}
          ${runActionButton(run, pending, "export", "Export", "Exporting…")}
          ${runActionButton(run, pending, "delete", "Delete", "Deleting…")}
        </div>
      </td>
    </tr>
  `;
}

function savedRunsBody(runLibrary: RunLibraryState): string {
  if (runLibrary.status === "loading") {
    return "<p>Loading local run files…</p>";
  }
  if (runLibrary.status === "unavailable") {
    return retryNotice(runLibrary.message);
  }
  const notice =
    runLibrary.notice.tone === "error"
      ? retryNotice(runLibrary.notice.message)
      : `<p class="notice is-${runLibrary.notice.tone}" role="status">${escapeHtml(runLibrary.notice.message)}</p>`;
  const { runs, isolated } = runLibrary.value;
  if (runs.length === 0) {
    return `${notice}<p>No saved runs yet. Every run you start will appear here.</p>`;
  }
  return `
    ${notice}
    <div class="table-scroll" tabindex="0" role="region" aria-label="Saved runs table">
      <table>
      <thead><tr><th>Track</th><th>Generations</th><th>Status</th><th>Run</th><th>Actions</th></tr></thead>
      <tbody>${runs.map((run) => savedRunRow(run, runLibrary.pending)).join("")}</tbody>
      </table>
    </div>
    ${
      isolated.length === 0
        ? ""
        : `<p role="status">${String(isolated.length)} damaged run record(s) were set aside. The other runs are unaffected.</p>`
    }
  `;
}

export function renderWelcome(
  runLibrary: RunLibraryState,
  presetGeometry: PresetGeometryState,
): string {
  const pending =
    runLibrary.status === "ready" ? runLibrary.pending : undefined;
  const forceSavedRunsOpen =
    runLibrary.status === "unavailable" ||
    (runLibrary.status === "ready" && runLibrary.notice.tone === "error");
  const savedRunCount =
    runLibrary.status === "ready"
      ? `${String(runLibrary.value.runs.length)} saved`
      : runLibrary.status === "loading"
        ? "Loading"
        : "No response yet";
  const recommendedTrack = TRACK_PRESETS[0];
  const recommendedPlan = TRAINING_PRESETS[0];
  const compiled =
    presetGeometry.status === "ready"
      ? presetGeometry.presets.find(
          (candidate) => candidate.track.id === recommendedTrack.id,
        )
      : undefined;
  return `
    <section class="page welcome-page" aria-labelledby="page-title">
      <div class="welcome-hero">
        <div class="welcome-intro">
          <h1 id="page-title" tabindex="-1">AI cars learn to race by evolution, and you watch.</h1>
          <div class="welcome-actions">
            <button class="button primary" type="button" data-action="begin-setup" ${pending?.action === "resume" ? "disabled" : ""}>
              Set up a race
              <span aria-hidden="true">→</span>
            </button>
          </div>
          <p class="next-hint">A good first track and plan are already picked. Nothing starts until you press Start training.</p>
        </div>
        <aside class="recommended" aria-label="Recommended first experiment">
          <div class="recommended-preview" aria-hidden="true">
            ${compiled === undefined ? "" : renderTrackSvg(compiled)}
          </div>
          <dl class="fact-list">
            <div><dt>Track</dt><dd>${recommendedTrack.name}${compiled === undefined ? "" : ` · ${String(Math.round(trackLengthMeters(compiled)))} m`}</dd></div>
            <div><dt>Training plan</dt><dd>${recommendedPlan.name}</dd></div>
            <div><dt>Cars</dt><dd>${String(recommendedPlan.settings.populationSize)} per generation, ${String(recommendedPlan.settings.generations)} generations</dd></div>
          </dl>
        </aside>
      </div>

      <ol class="loop-steps" aria-label="How EvoRacer works">
        <li><span aria-hidden="true">1</span><p><strong>Set up</strong> Pick a track and how long to train.</p></li>
        <li><span aria-hidden="true">2</span><p><strong>Watch</strong> Each generation of cars tries the track. The best ones breed the next.</p></li>
        <li><span aria-hidden="true">3</span><p><strong>Compare</strong> See whether the best car improved, and replay it.</p></li>
      </ol>

      <details class="disclosure saved-runs-panel" ${forceSavedRunsOpen ? 'open data-force-open="true"' : ""}>
        <summary>
          <h2 id="saved-runs-title">Saved runs</h2>
          <span class="chip">${savedRunCount}</span>
        </summary>
        <div class="disclosure-body">${savedRunsBody(runLibrary)}</div>
      </details>
    </section>
  `;
}
