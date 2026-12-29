/* Shared DOM handles + mutable state for the voice transcriber SPA.
 *
 * `els` is the single DOM lookup table; `state` is the single mutable
 * store. Every other module imports from here — nothing else holds
 * module-level mutable state. ES modules are deferred, so the
 * getElementById calls below run after index.html has fully parsed.
 */

'use strict';

export const els = {
  recordHeadLine:   document.getElementById('recordHeadLine'),
  ffmpegNotice:     document.getElementById('ffmpegNotice'),
  ffmpegCommand:    document.getElementById('ffmpegCommand'),
  ffmpegCopy:       document.getElementById('ffmpegCopy'),
  ffmpegRecheck:    document.getElementById('ffmpegRecheck'),
  recordBtn:        document.getElementById('recordBtn'),
  resumeBtn:        document.getElementById('resumeBtn'),
  recordLabel:      document.getElementById('recordLabel'),
  recordTimer:      document.getElementById('recordTimer'),
  recordStatus:     document.getElementById('recordStatus'),
  micNotice:        document.getElementById('micNotice'),
  peakMeter:        document.getElementById('peakMeter'),
  peakRows:         document.getElementById('peakRows'),
  levelCheck:       document.getElementById('levelCheck'),

  transcript:       document.getElementById('transcript'),
  polished:         document.getElementById('polished'),
  textView:         document.getElementById('textView'),
  textMeta:         document.getElementById('textMeta'),
  textVerbs:        document.getElementById('textVerbs'),
  copyText:         document.getElementById('copyText'),
  saveTranscript:   document.getElementById('saveTranscript'),

  polishModel:        document.getElementById('polishModel'),
  polishStyle:        document.getElementById('polishStyle'),
  polishPromptPreview: document.getElementById('polishPromptPreview'),
  promptSheet:        document.getElementById('promptSheet'),
  promptSheetNote:    document.getElementById('promptSheetNote'),
  openPromptSheet:    document.getElementById('openPromptSheet'),
  polishBtn:          document.getElementById('polishBtn'),

  historyHeadLine:  document.getElementById('historyHeadLine'),
  analyticsSummary: document.getElementById('analyticsSummary'),
  latestCard:       document.getElementById('latestCard'),
  latestWhen:       document.getElementById('latestWhen'),
  latestOpen:       document.getElementById('latestOpen'),
  latestText:       document.getElementById('latestText'),
  latestMeta:       document.getElementById('latestMeta'),
  latestCopy:       document.getElementById('latestCopy'),
  latestMore:       document.getElementById('latestMore'),
  historyGroups:    document.getElementById('historyGroups'),
  selectBar:        document.getElementById('selectBar'),
  selectCount:      document.getElementById('selectCount'),
  selectCancel:     document.getElementById('selectCancel'),
  copySelection:    document.getElementById('copySelection'),
  cleanAll:         document.getElementById('cleanAll'),
  deleteAllSheet:   document.getElementById('deleteAllSheet'),
  confirmDeleteAll: document.getElementById('confirmDeleteAll'),
  loadMoreHistory:  document.getElementById('loadMoreHistory'),
  takeSheet:        document.getElementById('takeSheet'),
  takeCard:         document.getElementById('takeCard'),
  takeDetail:       document.getElementById('takeDetail'),
  takeSheetTitle:   document.getElementById('takeSheetTitle'),
  takeSheetText:    document.getElementById('takeSheetText'),
  takeCopy:         document.getElementById('takeCopy'),
  takeMore:         document.getElementById('takeMore'),
  takeKeptChip:     document.getElementById('takeKeptChip'),
  takeToast:        document.getElementById('takeToast'),
  paneSettings:     document.getElementById('paneSettings'),
  settingsToast:    document.getElementById('settingsToast'),
  takeSheetDownload: document.getElementById('takeSheetDownload'),
  takeDownload:     document.getElementById('takeDownload'),
  downloadSheet:    document.getElementById('downloadSheet'),
  takeLength:       document.getElementById('takeLength'),
  takeWords:        document.getElementById('takeWords'),
  takeRecorded:     document.getElementById('takeRecorded'),
  takeSize:         document.getElementById('takeSize'),
  takePlayer:       document.getElementById('takePlayer'),
  takeTracks:       document.getElementById('takeTracks'),
  takeAudio:        document.getElementById('takeAudio'),
  takeAudioLoad:    document.getElementById('takeAudioLoad'),
  takeAudioNote:    document.getElementById('takeAudioNote'),
  takeShareText:    document.getElementById('takeShareText'),
  takeShareAudio:   document.getElementById('takeShareAudio'),
  takeLanguage:     document.getElementById('takeLanguage'),
  takeSource:       document.getElementById('takeSource'),
  takeQuality:      document.getElementById('takeQuality'),
  takeServedBy:     document.getElementById('takeServedBy'),
  takeDelete:       document.getElementById('takeDelete'),

  resetBtn:         document.getElementById('resetBtn'),
  appendToggle:     document.getElementById('appendToggle'),
  incognitoToggle:  document.getElementById('incognitoToggle'),


  languageSelect:   document.getElementById('languageSelect'),
  translateToggle:  document.getElementById('translateToggle'),
  micSelect:        document.getElementById('micSelect'),
  recordQuality:    document.getElementById('recordQuality'),
  recordCapture:    document.getElementById('recordCapture'),
  recordSources:    document.getElementById('recordSources'),
  twoMicsSegment:   document.getElementById('twoMicsSegment'),
  twoMics:          document.getElementById('twoMics'),
  secondMic:        document.getElementById('secondMic'),
  computerFrom:     document.getElementById('computerFrom'),
  computerInput:    document.getElementById('computerInput'),
  computerSilent:   document.getElementById('computerSilent'),
  downloadTracks:   document.getElementById('downloadTracks'),
  downloadTrack:    document.getElementById('downloadTrack'),
  downloadTracksNote: document.getElementById('downloadTracksNote'),
  downloadOriginalNote: document.getElementById('downloadOriginalNote'),
  sourcesItem:      document.getElementById('sourcesItem'),
  computerBanner:   document.getElementById('computerAudio'),
  settingsQuality:  document.getElementById('settingsQuality'),
  forceBuiltinMic:  document.getElementById('forceBuiltinMic'),
  gainBoostToggle:  document.getElementById('gainBoostToggle'),
  gainBoostDb:      document.getElementById('gainBoostDb'),
  taskOsToggle:            document.getElementById('taskOsToggle'),
  vadAutoStopToggle:       document.getElementById('vadAutoStopToggle'),
  liveTranscriptionToggle: document.getElementById('liveTranscriptionToggle'),
  autoStopSilence:  document.getElementById('autoStopSilence'),
  retentionDays:    document.getElementById('retentionDays'),
  buildInfo:        document.getElementById('buildInfo'),
  buildReadout:     document.getElementById('buildReadout'),

};

export const state = {
  sessionId:   null,
  downloadId:  null,        // the take the recorder card's Download audio gets
  downloadTake: {},         // that take's {tracks, channels}
  // Tracks the most recent incognito session so we can DELETE it
  // from the server when the user starts another recording or hits
  // Reset — keeps incognito sessions from piling up on disk even
  // though they're already filtered out of the History list.
  incognitoSessionId: null,
  uploadChain: Promise.resolve(),  // serializes uploads so server appends in order
  pendingUploads: 0,
  bytesSent:   0,           // running total of chunk bytes uploaded
  hadDroppedChunk: false,   // a /chunk POST exhausted its retries this take
  startedAt:   0,
  timer:       null,
  levelTimer:  null,
  audioCtx:    null,
  analyser:    null,
  wakeLock:    null,        // active screen WakeLockSentinel while recording
  mode:        'idle',      // the take lifecycle state; written only by take.js
  config:      null,
  services:    null,          // last /api/status reply; null until one lands (or after a failed poll)
  servicesFailed: false,      // the last /api/status poll failed (said as such, never as "up")
  historyTotal: null,         // the History list's `total`, which its header line counts
  historyTakes: [],           // every loaded History row, newest first
  historySelecting: false,    // History is in Select mode
  historySelected: new Set(), // session ids picked in Select mode
  historyOpenId: null,        // the take shown in the wide layout's detail pane
  configIsFallback: false,  // true while running on applyConfigDefaults()'s
                            // offline defaults — a later visit re-fetches
                            // the real server config
  transcript:  '',
  polished:    '',
  textView:    'transcript',  // which version the Text card shows: 'transcript' | 'polished'
  take:        null,          // {at: Date, seconds: number} for the take in the Text card, if any
  polishStyle: '',            // label of the style the shown polish used
  polishing:   false,         // a polish request is in flight
  mimeType:    null,
  // Latency-collapse plumbing.
  eventSource: null,         // open SSE stream against /api/sessions/{id}/events
  partialVersion: 0,         // last partial version we accepted
  partialBaseTranscript: '', // transcript prefix when Append mode is on
  vadSilenceSince: 0,        // ms timestamp of the last loud sample (0 = never)
  vadStopFired: false,       // guard so the auto-stop fires once per take
  vadStatusOwnedUntil: 0,    // VAD owns the status line until this ms timestamp
  backgroundFinalized: false, // take was finalised because the app got backgrounded
  forceAppend: false,         // this take appends regardless of the Append toggle (Resume)
};

// Pick up a `?token=…` from the URL on first load (typical when the
// user opens the tokenised URL the tray copied or `last_tunnel_url.txt`
// emitted), persist it to localStorage, and strip it from the visible
// URL so the bookmark / Home Screen icon stays clean. From then on
// every API fetch attaches `Authorization: Bearer <token>`.
export const TOKEN_KEY = 'vt_auth_token';

export function getStoredToken() {
  try { return localStorage.getItem(TOKEN_KEY) || ''; }
  catch (_) { return ''; }
}

export function captureTokenFromURL() {
  try {
    const url = new URL(window.location.href);
    const tok = url.searchParams.get('token');
    if (!tok) return;
    try { localStorage.setItem(TOKEN_KEY, tok); } catch (_) {}
    url.searchParams.delete('token');
    const clean = url.pathname + (url.search ? url.search : '') + url.hash;
    window.history.replaceState({}, '', clean);
  } catch (_) {}
}
