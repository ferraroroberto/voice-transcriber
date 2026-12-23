// Vitest tests for the session event stream in partials.js. Run with:
//
//   npm install
//   npx vitest run app/webapp/static/__tests__/
//
// partials.js is the shipped module; the network, EventSource and sibling
// modules are fakes. The stream must open with a single-use ticket minted over
// an authenticated request, never with the bearer token in the URL, and a
// dropped connection must open again with a new ticket (the first is spent).

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

const h = vi.hoisted(() => ({
  els: { transcript: { value: '' } },
  state: { config: null, eventSource: null, transcript: '', partialVersion: 0 },
  authFetch: vi.fn(),
}));

vi.mock('../state.js', () => ({ els: h.els, state: h.state }));
vi.mock('../api.js', () => ({ authFetch: h.authFetch }));
vi.mock('../record/take.js', () => ({ isTake: () => true }));
vi.mock('../ui.js', () => ({ formatBytes: String, renderTextCard: vi.fn() }));

import { closePartialStream, openPartialStream } from '../record/partials.js';

class FakeEventSource {
  static instances = [];
  constructor(url) {
    this.url = url;
    this.closed = false;
    FakeEventSource.instances.push(this);
  }
  addEventListener() {}
  close() { this.closed = true; }
}

let ticketCount;
const settle = async () => { for (let i = 0; i < 5; i += 1) await Promise.resolve(); };

describe('openPartialStream', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    FakeEventSource.instances = [];
    ticketCount = 0;
    h.state.config = null;
    h.state.eventSource = null;
    h.authFetch.mockReset();
    h.authFetch.mockImplementation(async () => {
      ticketCount += 1;
      return { ok: true, json: async () => ({ ticket: `t${ticketCount}` }) };
    });
    vi.stubGlobal('EventSource', FakeEventSource);
    vi.stubGlobal('window', { EventSource: FakeEventSource });
    vi.spyOn(console, 'warn').mockImplementation(() => {});
  });

  afterEach(() => {
    closePartialStream();
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('opens the stream with a minted ticket and no token in the URL', async () => {
    openPartialStream('s1');
    await settle();

    expect(h.authFetch).toHaveBeenCalledWith('/api/sessions/s1/events-ticket', { method: 'POST' });
    expect(FakeEventSource.instances).toHaveLength(1);
    expect(FakeEventSource.instances[0].url).toBe('/api/sessions/s1/events?ticket=t1');
    expect(FakeEventSource.instances[0].url).not.toContain('token=');
  });

  it('opens again with a new ticket after the connection drops', async () => {
    openPartialStream('s1');
    await settle();
    FakeEventSource.instances[0].onerror();
    expect(FakeEventSource.instances[0].closed).toBe(true);

    await vi.advanceTimersByTimeAsync(1000);
    await settle();

    expect(FakeEventSource.instances).toHaveLength(2);
    expect(FakeEventSource.instances[1].url).toBe('/api/sessions/s1/events?ticket=t2');
  });

  it('stops retrying after a few drops', async () => {
    openPartialStream('s1');
    await settle();
    for (let i = 0; i < 8; i += 1) {
      const last = FakeEventSource.instances[FakeEventSource.instances.length - 1];
      last.onerror();
      await vi.advanceTimersByTimeAsync(1000);
      await settle();
    }

    expect(FakeEventSource.instances).toHaveLength(6);
  });

  it('opens nothing when the take ends before the ticket arrives', async () => {
    openPartialStream('s1');
    closePartialStream();
    await settle();

    expect(FakeEventSource.instances).toHaveLength(0);
  });

  it('opens nothing when the ticket request is refused', async () => {
    h.authFetch.mockResolvedValue({ ok: false, status: 401 });
    openPartialStream('s1');
    await settle();

    expect(FakeEventSource.instances).toHaveLength(0);
  });

  it('opens nothing when rolling transcription is switched off', async () => {
    h.state.config = { rolling_transcription_enabled: false };
    openPartialStream('s1');
    await settle();

    expect(h.authFetch).not.toHaveBeenCalled();
  });
});
