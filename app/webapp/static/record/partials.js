/* Rolling-transcription SSE — subscribes to the per-session partial
 * stream and merges incoming partials into the transcript box live,
 * so the user sees text appear while still talking instead of only
 * after the take finishes.
 */

'use strict';

import { authFetch } from '../api.js';
import { els, state } from '../state.js';
import { isTake } from './take.js';
import { formatBytes, renderTextCard } from '../ui.js';

// Bumped on every open and close, so a ticket request or a retry timer that
// outlives its stream sees it was superseded and does nothing.
let streamGeneration = 0;
// How many times one take's stream re-opens after the connection drops.
const MAX_REOPENS = 5;
const REOPEN_DELAY_MS = 1000;

export function openPartialStream(sessionId) {
  closePartialStream();
  // Subscribe unless the server *explicitly* reports rolling transcription
  // disabled. A missing flag — e.g. a transient /api/config failure that
  // fell back to client defaults, common on a cold-waking Tailscale link —
  // must NOT silently kill live partials: chunk upload + /finish still
  // deliver the final transcript, which masks the loss.
  if (state.config && state.config.rolling_transcription_enabled === false) return;
  if (!('EventSource' in window)) return;
  connectPartialStream(sessionId, streamGeneration, 0);
}

// EventSource cannot send an Authorization header, so the stream opens with a
// single-use ticket minted over an authenticated request instead of the token.
// A ticket is spent on connect, so a dropped connection re-opens with a new one.
async function connectPartialStream(sessionId, generation, reopens) {
  let ticket;
  try {
    const r = await authFetch(`/api/sessions/${sessionId}/events-ticket`, { method: 'POST' });
    if (!r.ok) throw new Error(`ticket request failed (${r.status})`);
    ticket = (await r.json()).ticket;
  } catch (err) {
    console.warn('Partial stream ticket failed', err);
    return;
  }
  if (generation !== streamGeneration || !ticket) return;
  let es;
  try {
    es = new EventSource(`/api/sessions/${sessionId}/events?ticket=${encodeURIComponent(ticket)}`);
  } catch (err) {
    console.warn('EventSource open failed', err);
    return;
  }
  state.eventSource = es;
  es.addEventListener('partial', (e) => {
    try {
      const data = JSON.parse(e.data);
      applyPartial(data);
    } catch (_) {}
  });
  es.addEventListener('final', (e) => {
    // Final transcript arrived via SSE — leave the user-facing
    // settling to onRecorderStopped which also handles status, history
    // refresh, and the auto-copy. Close the stream so we don't hold
    // the connection open after the take ends.
    closePartialStream();
  });
  es.onerror = () => {
    // The browser would retry the same URL, whose ticket is already spent, so
    // close it and open a fresh one — a few times, then leave the take to its
    // /finish, which still delivers the final transcript.
    try { es.close(); } catch (_) {}
    if (generation !== streamGeneration || reopens >= MAX_REOPENS) return;
    state.eventSource = null;
    setTimeout(() => {
      if (generation === streamGeneration) {
        connectPartialStream(sessionId, generation, reopens + 1);
      }
    }, REOPEN_DELAY_MS);
  };
}

export function closePartialStream() {
  streamGeneration += 1;
  if (state.eventSource) {
    try { state.eventSource.close(); } catch (_) {}
    state.eventSource = null;
  }
}

function applyPartial(data) {
  if (!data || typeof data.transcript !== 'string') return;
  if (typeof data.version === 'number') {
    if (data.version < state.partialVersion) return; // stale
    state.partialVersion = data.version;
  }
  const merged = state.partialBaseTranscript
    ? state.partialBaseTranscript + '\n\n' + data.transcript
    : data.transcript;
  state.transcript = merged;
  els.transcript.value = merged;
  renderTextCard();
  if (isTake('recording') && Date.now() >= state.vadStatusOwnedUntil) {
    els.recordStatus.textContent =
      `Recording · partial v${state.partialVersion} · ${formatBytes(state.bytesSent)} streamed`;
  }
}
