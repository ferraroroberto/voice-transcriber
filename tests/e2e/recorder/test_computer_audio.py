"""Mic and computer audio land in separate channels of one take.

Both inputs are synthetic tones of their own pitch (mic 440 Hz, computer
1500 Hz, itself stereo), so the real graph and lossless worklet are checked: each
channel of the uploaded WAV must hold its own tone and none of the other. Only
the session API is mocked. ``desktop_only``: the source picker is Chromium's.

A silent source is warned about, and the computer side can come from an
input device (2300 Hz here) with no share prompt.

To watch it fail: in ``sources.js`` connect both ``mono`` nodes to merger input 0.
"""

from __future__ import annotations

import json
import math
import re
import statistics
import struct
import subprocess
from pathlib import Path

import pytest
from playwright.sync_api import Page, Request, Route, expect

from src.audio.ffmpeg_tool import find_ffmpeg
from src.no_window import NO_WINDOW
from tests.e2e._helpers import mock_session_apis, start_recording
from tests.e2e._surface import surface

pytestmark = [pytest.mark.smoke, pytest.mark.desktop_only]

_FAKE_INPUTS = """() => {
  const tone = async (hz, channels) => {
    const ctx = new AudioContext({ sampleRate: 48000 });
    await ctx.resume();
    const osc = ctx.createOscillator();
    osc.frequency.value = hz;
    const level = ctx.createGain();
    level.gain.value = 0.5;
    const out = ctx.createMediaStreamDestination();
    out.channelCount = channels;
    osc.connect(level).connect(out);
    osc.start();
    return out.stream;
  };
  navigator.mediaDevices.getUserMedia = () => tone(440, 1);
  navigator.mediaDevices.getDisplayMedia = async () => {
    const stream = await tone(1500, 2);
    window.__shared = stream.getAudioTracks()[0];
    return stream;
  };
  window.__hide = () => {
    Object.defineProperty(document, 'visibilityState', { value: 'hidden', configurable: true });
    document.dispatchEvent(new Event('visibilitychange'));
  };
}"""


def _open(page: Page, base_url: str) -> None:
    """Load the page with no saved "Computer from" input, whatever this PC has saved."""

    def _config(route: Route) -> None:
        if route.request.method != "GET":
            route.fallback()
            return
        answer = route.fetch()
        route.fulfill(response=answer, json={**answer.json(), "computer_input_id": ""})

    page.route("**/api/config", _config)
    page.goto(f"{base_url}/", wait_until="domcontentloaded")


def _power(samples: list[int], hz: int, rate: int) -> float:
    """Share of full scale that ``samples`` holds at ``hz``."""
    step = 2 * math.pi * hz / rate
    real = sum(s * math.cos(step * i) for i, s in enumerate(samples))
    imag = sum(s * math.sin(step * i) for i, s in enumerate(samples))
    return 2 * math.hypot(real, imag) / len(samples) / 0x800000


def _steady_power(samples: list[int], hz: int, rate: int) -> float:
    """The median ``_power`` of 100 ms windows. A busy PC can glitch the fake
    stream; the phase jump would cancel the tone over one long window."""
    size = rate // 10
    return statistics.median(
        _power(samples[i:i + size], hz, rate) for i in range(0, len(samples) - size + 1, size)
    )


def test_both_sources_record_as_two_separate_channels(authed_page: Page, base_url: str) -> None:
    page = authed_page
    mock_session_apis(page, "spoken words")
    chunks: list[bytes] = []
    created: list[dict] = []

    def _keep(request: Request) -> None:
        path = request.url.split("?")[0]
        if path.endswith("/chunk"):
            chunks.append(request.post_data_buffer or b"")
        elif path.endswith("/api/sessions") and request.method == "POST":
            created.append(json.loads(request.post_data or "{}"))

    page.on("request", _keep)
    page.add_init_script(f"({_FAKE_INPUTS})()")
    _open(page, base_url)
    if not page.evaluate("Boolean(navigator.userAgentData)"):
        pytest.skip("this browser is not offered the source picker")

    # Voice is dictation: no picker, whatever was picked before.
    expect(page.locator("#sourcesItem")).to_be_hidden()
    page.click('#recordQuality [data-quality="studio"]')
    page.click('#recordSources [data-sources="both"]')
    banner = page.locator("#computerAudio")
    expect(banner).to_be_hidden()

    start_recording(page)
    expect(banner).to_have_text("Recording computer audio")
    expect(page.locator("#recordCapture")).to_have_text(re.compile(r"Lossless · [\d.]+ kHz · 2 channels"))
    expect(page.locator(".peak-name")).to_have_text(["Mic", "Computer"])
    page.wait_for_timeout(1500)
    # Turning to the call being recorded must not end the take.
    page.evaluate("window.__hide()")
    page.wait_for_timeout(300)
    expect(page.locator("#recordBtn")).to_have_attribute("aria-pressed", "true")
    surface(page, "record.computer-audio")
    # The share ending does.
    page.evaluate("window.__shared.dispatchEvent(new Event('ended'))")
    expect(page.locator("#recordBtn")).to_have_attribute("aria-pressed", "false", timeout=10_000)
    expect(page.locator("#recordStatus")).to_contain_text("Computer audio sharing stopped")
    expect(banner).to_be_hidden()
    assert created[0]["channels"] == ["mic", "computer"], created

    take = b"".join(chunks)
    tag, channels, rate = struct.unpack("<HHI", take[20:28])
    assert (tag, channels) == (1, 2)
    data = take[44:]
    frames = [data[i:i + 6] for i in range(24000 * 6, 48000 * 6, 6)]
    mic = [int.from_bytes(f[:3], "little", signed=True) for f in frames]
    computer = [int.from_bytes(f[3:], "little", signed=True) for f in frames]
    assert _steady_power(mic, 440, rate) > 0.3 and _steady_power(mic, 1500, rate) < 0.01
    assert _steady_power(computer, 1500, rate) > 0.3 and _steady_power(computer, 440, rate) < 0.01


@pytest.mark.skipif(find_ffmpeg() is None, reason="needs ffmpeg to decode Opus")
def test_a_high_take_encodes_both_sources_apart_and_offers_each(
    authed_page: Page, base_url: str, tmp_path: Path,
) -> None:
    page = authed_page
    mock_session_apis(page, "spoken words")
    chunks: list[bytes] = []
    page.on("request", lambda r: chunks.append(r.post_data_buffer or b"")
            if r.url.split("?")[0].endswith("/chunk") else None)
    page.add_init_script(f"({_FAKE_INPUTS})()")
    _open(page, base_url)
    if not page.evaluate("Boolean(navigator.userAgentData)"):
        pytest.skip("this browser is not offered the source picker")
    page.click('#recordQuality [data-quality="high"]')
    page.click('#recordSources [data-sources="both"]')
    start_recording(page)
    page.wait_for_timeout(2500)
    page.click("#recordBtn")
    expect(page.locator("#recordBtn")).to_have_attribute("aria-pressed", "false", timeout=10_000)

    master = tmp_path / "take.webm"
    master.write_bytes(b"".join(chunks))
    pcm = subprocess.run(
        [str(find_ffmpeg()), "-v", "error", "-i", str(master), "-ar", "48000", "-f", "s24le", "-"],
        check=True, capture_output=True, creationflags=NO_WINDOW, timeout=60,
    ).stdout
    # Six bytes a frame: a mono file would fail both checks below.
    frames = [pcm[i:i + 6] for i in range(24000 * 6, len(pcm) - 6, 6)]
    mic = [int.from_bytes(f[:3], "little", signed=True) for f in frames]
    computer = [int.from_bytes(f[3:], "little", signed=True) for f in frames]
    assert _steady_power(mic, 440, 48000) > 0.3 and _steady_power(mic, 1500, 48000) < 0.01
    assert _steady_power(computer, 1500, 48000) > 0.3 and _steady_power(computer, 440, 48000) < 0.01

    asked: list[str] = []

    def _audio(route: Route) -> None:
        asked.append(route.request.url.split("/audio?")[1])
        route.fulfill(body=b"audio", content_type="audio/wav",
                      headers={"Content-Disposition": 'attachment; filename="take.wav"'})

    page.route("**/api/sessions/*/audio**", _audio)
    sheet = page.locator("#downloadSheet")
    sources = sheet.locator("#downloadTrack .segmented-item")
    original = sheet.locator('[data-format="original"]')
    page.set_viewport_size({"width": 390, "height": 844})
    for source, choice in (("Both", "original"), ("Track 1 (mic)", "wav"), ("Track 2 (computer)", "wav")):
        page.click("#takeDownload")
        expect(sources).to_have_text(["Both", "Track 1 (mic)", "Track 2 (computer)"])
        expect(sources.nth(0)).to_have_attribute("aria-pressed", "true")
        sheet.get_by_role("button", name=source, exact=True).click()
        expect(original).to_be_visible(visible=source == "Both")
        expect(sheet.locator("#downloadOriginalNote")).to_be_visible(visible=source == "Both")
        assert sheet.evaluate("""(s) => [...s.querySelectorAll('#downloadTrack .segmented-item')]
            .filter((i) => i.scrollWidth > i.clientWidth).map((i) => i.textContent)""") == []
        if source == "Track 2 (computer)":
            surface(page, "history.download-sheet")
        with page.expect_download():
            sheet.locator(f'[data-format="{choice}"]').click()
    assert asked == ["format=original", "format=wav&track=1", "format=wav&track=2"]


def test_computer_only_is_one_channel_and_a_refused_share_says_so(
    authed_page: Page, base_url: str,
) -> None:
    page = authed_page
    mock_session_apis(page, "spoken words")
    page.add_init_script(f"({_FAKE_INPUTS})()")
    _open(page, base_url)
    if not page.evaluate("Boolean(navigator.userAgentData)"):
        pytest.skip("this browser is not offered the source picker")
    page.click('#recordQuality [data-quality="studio"]')
    page.click('#recordSources [data-sources="computer"]')
    start_recording(page)
    expect(page.locator("#recordCapture")).to_have_text(re.compile(r"Lossless · [\d.]+ kHz · 1 channel$"))
    expect(page.locator(".peak-name")).to_have_text(["Computer"])
    page.click("#recordBtn")
    expect(page.locator("#recordBtn")).to_have_attribute("aria-pressed", "false", timeout=10_000)

    page.evaluate("""() => { navigator.mediaDevices.getDisplayMedia = async () => {
        throw new DOMException('dismissed', 'NotAllowedError'); }; }""")
    page.click("#recordBtn")
    expect(page.locator("#toast")).to_contain_text("Computer audio was not shared")
    expect(page.locator("#computerAudio")).to_be_hidden()
    expect(page.locator("#recordBtn")).to_be_enabled()


# A share that carries no sound until `__unmute` is called.
_SILENT_SHARE = """() => {
  navigator.mediaDevices.getDisplayMedia = async () => {
    const ctx = new AudioContext({ sampleRate: 48000 });
    await ctx.resume();
    const osc = ctx.createOscillator();
    const level = ctx.createGain();
    level.gain.value = 0;
    const out = ctx.createMediaStreamDestination();
    osc.connect(level).connect(out);
    osc.start();
    window.__unmute = () => { level.gain.value = 0.5; };
    return out.stream;
  };
}"""


def test_a_silent_computer_track_is_warned_about_until_it_is_heard(
    authed_page: Page, base_url: str,
) -> None:
    page = authed_page
    mock_session_apis(page, "spoken words")
    page.add_init_script(f"({_FAKE_INPUTS})(); ({_SILENT_SHARE})()")
    _open(page, base_url)
    if not page.evaluate("Boolean(navigator.userAgentData)"):
        pytest.skip("this browser is not offered the source picker")
    page.click('#recordQuality [data-quality="studio"]')
    page.click('#recordSources [data-sources="both"]')
    warning = page.locator("#computerSilent")
    start_recording(page)
    expect(warning).to_be_hidden()
    expect(warning).to_have_text(
        "No computer audio: is the app playing through your default output?", timeout=12_000)
    surface(page, "record.computer-silent")
    page.evaluate("window.__unmute()")
    expect(warning).to_be_hidden()
    page.click("#recordBtn")
    expect(page.locator("#recordBtn")).to_have_attribute("aria-pressed", "false", timeout=10_000)


# Two inputs of one mixer, so of one group: the mic (440 Hz), which is also the
# system default, and the stream mix (2300 Hz). The share prompt must never open.
_FAKE_DEVICES = """() => {
  const tone = async (hz, deviceId) => {
    const ctx = new AudioContext({ sampleRate: 48000 });
    await ctx.resume();
    const osc = ctx.createOscillator();
    osc.frequency.value = hz;
    const level = ctx.createGain();
    level.gain.value = 0.5;
    const out = ctx.createMediaStreamDestination();
    out.channelCount = 1;
    osc.connect(level).connect(out);
    osc.start();
    const track = out.stream.getAudioTracks()[0];
    const settings = track.getSettings.bind(track);
    track.getSettings = () => ({ ...settings(), deviceId });
    return out.stream;
  };
  navigator.mediaDevices.enumerateDevices = async () => [
    { kind: 'audioinput', deviceId: 'default', groupId: 'a', label: 'Default - Desk mic' },
    { kind: 'audioinput', deviceId: 'mic-1', groupId: 'a', label: 'Desk mic' },
    { kind: 'audioinput', deviceId: 'mix-1', groupId: 'a', label: 'Stream mix (Virtual Audio Mixer Device)' },
  ];
  window.__asked = [];
  navigator.mediaDevices.getUserMedia = ({ audio }) => {
    const id = audio?.deviceId?.exact || 'default';
    window.__asked.push(id);
    return tone(id === 'mix-1' ? 2300 : 440, id);
  };
  navigator.mediaDevices.getDisplayMedia = () => { throw new Error('share prompt opened'); };
}"""


def test_the_computer_side_records_from_a_chosen_input_and_the_pick_is_saved(
    authed_page: Page, base_url: str,
) -> None:
    page = authed_page
    mock_session_apis(page, "spoken words")
    saved: list[dict] = []
    chunks: list[bytes] = []

    def _config(route: Route) -> None:
        if route.request.method != "POST":
            route.fallback()
            return
        patch = json.loads(route.request.post_data or "{}")
        saved.append(patch)
        route.fulfill(json={"ok": True, "config": patch})

    page.route("**/api/config", _config)
    page.on("request", lambda r: chunks.append(r.post_data_buffer or b"")
            if r.url.split("?")[0].endswith("/chunk") else None)
    page.add_init_script(f"({_FAKE_DEVICES})()")
    page.goto(f"{base_url}/", wait_until="domcontentloaded")
    if not page.evaluate("Boolean(navigator.userAgentData)"):
        pytest.skip("this browser is not offered the source picker")
    picker = page.locator("#computerInput")
    page.click('#recordQuality [data-quality="studio"]')
    expect(picker).to_be_hidden()
    page.click('#recordSources [data-sources="both"]')
    with page.expect_response(lambda r: r.url.endswith("/api/config") and r.request.method == "POST"):
        picker.select_option(value="mix-1")
    assert saved == [{"computer_input_id": "mix-1"}]

    # No source label is cut off, with all four on offer.
    assert page.evaluate("""() => [...document.querySelectorAll('#recordSources .segmented-item')]
        .filter((s) => s.scrollWidth > s.clientWidth).map((s) => s.textContent)""") == []
    start_recording(page)
    expect(picker).to_be_disabled()
    expect(page.locator(".peak-name")).to_have_text(["Mic", "Computer"])
    page.wait_for_timeout(1500)
    surface(page, "record.computer-input")
    page.click("#recordBtn")
    expect(page.locator("#recordBtn")).to_have_attribute("aria-pressed", "false", timeout=10_000)

    take = b"".join(chunks)
    _, channels, rate = struct.unpack("<HHI", take[20:28])
    assert channels == 2
    data = take[44:]
    frames = [data[i:i + 6] for i in range(24000 * 6, 48000 * 6, 6)]
    computer = [int.from_bytes(f[3:], "little", signed=True) for f in frames]
    assert _power(computer, 2300, rate) > 0.3 and _power(computer, 440, rate) < 0.01

    # The long device name pushes nothing out of the card.
    for width in (390, 1280):
        page.set_viewport_size({"width": width, "height": 900})
        assert page.evaluate("""() => {
            const card = document.querySelector('.recorder-card').getBoundingClientRect();
            return [...document.querySelectorAll('.recorder-card *')].filter((e) => {
                const box = e.getBoundingClientRect();
                return box.width && (box.right > card.right || box.left < card.left);
            }).map((e) => e.id || String(e.className));
        }""") == [], width

    # The mic itself is refused as the computer side, picked by name or as the
    # system default, and nothing records.
    picker.select_option(label="Desk mic")
    chunks.clear()
    for mic in ("mic-1", ""):
        page.evaluate("(id) => { document.querySelector('#micSelect').value = id; }", mic)
        page.click("#recordBtn")
        expect(page.locator("#recordStatus")).to_have_text(
            "Not recording. Mic and computer are one device: choose another computer input")
        expect(page.locator("#recordBtn")).to_be_enabled()
        expect(page.locator("#recordBtn")).to_have_attribute("aria-pressed", "false")
    assert chunks == []

    # A reload keeps the pick, so the next tap cannot record the mic alone unseen.
    page.reload(wait_until="domcontentloaded")
    expect(page.locator('#recordSources [data-sources="both"]')).to_have_attribute("aria-pressed", "true")


def test_an_empty_both_take_names_each_silent_source_and_offers_no_download(
    authed_page: Page, base_url: str,
) -> None:
    page = authed_page
    mock_session_apis(page, "")
    finished: list[dict] = []

    def _finish(route: Route) -> None:
        finished.append(json.loads(route.request.post_data or "{}"))
        route.fulfill(json={"transcript": "", "silent": True, "dbfs": -120})

    page.route("**/api/sessions/*/finish**", _finish)
    page.add_init_script(
        f"({_FAKE_INPUTS})(); ({_SILENT_SHARE})();"
        "navigator.mediaDevices.getUserMedia = () => navigator.mediaDevices.getDisplayMedia();")
    _open(page, base_url)
    if not page.evaluate("Boolean(navigator.userAgentData)"):
        pytest.skip("this browser is not offered the source picker")
    page.click('#recordQuality [data-quality="high"]')
    page.click('#recordSources [data-sources="both"]')
    start_recording(page)
    warning = page.locator("#computerSilent")
    expect(warning).to_contain_text("No sound from the mic", timeout=12_000)
    expect(warning).to_contain_text("No computer audio")
    page.click("#recordBtn")
    expect(page.locator("#recordStatus")).to_contain_text("Empty audio", timeout=10_000)
    expect(page.locator("#takeDownload")).to_be_hidden()

    # What the server logs, so a silent take can be traced to a source.
    sources = finished[0]["capture"]["sources"]
    assert [(s["name"], s["source_db"], s["recorded_db"]) for s in sources] == [
        ("mic", None, None), ("computer", None, None)]
