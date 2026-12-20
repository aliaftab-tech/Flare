"""Offline checks for Skydive-grade intelligence, voice safety, and grounding."""
import asyncio
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from freefall import instant
from freefall.audio.utterance import clean_transcript, is_stop
from freefall.config import Config
from freefall.live.agent import LiveAgent
from freefall.live.base import LiveEvent
from freefall.live.fake import FakeLiveBackend
from freefall.live.resolve import match_ax
from freefall.server.session import Session
from freefall.types import Frame


@pytest.mark.parametrize("phrase", ["scroll", "scroll karo", "scrool kr", "scroll once", "scroll up karo"])
@pytest.mark.parametrize("width,height", [(320, 240), (801, 601), (1080, 1920), (1920, 1080)])
@pytest.mark.parametrize("where", ["left", "bottom", "outside", "right", "unknown"])
def test_one_wheel_step_at_center(phrase, width, height, where):
    pointer = {"left": (1, 5), "bottom": (10, height - 1), "outside": (-10, -1),
               "right": (width - 1, 1), "unknown": None}[where]
    lines = instant.plan(instant.match(phrase), width, height, pointer)
    distance = -120 if phrase == "scroll up karo" else 120
    assert lines == [f"scroll {width // 2} {height // 2} 0 {distance}"]


@pytest.mark.parametrize("suffix", ["karo", "kr", "kro", "kar", "krdo"])
@pytest.mark.parametrize("direction", ["upar", "up", "ooper", "niche", "down", "neeche"])
@pytest.mark.parametrize("order", ["{} scroll", "scroll {}"])
def test_roman_urdu_single_steps(direction, suffix, order):
    text = order.format(direction) + " " + suffix
    action = instant.match(clean_transcript(text))
    assert action.kind == "scroll"
    assert action.dy == (-120 if direction in {"upar", "up", "ooper"} else 120)


@pytest.mark.parametrize("word", ["bas", "nahi ye nahi", "stop", "cancel", "band karo"])
@pytest.mark.parametrize("prefix", ["", "please ", "hey ", "okay "])
@pytest.mark.parametrize("ending", ["", "!", ".", " please", " [music]"])
def test_only_whole_corrections_stop(word, prefix, ending):
    assert is_stop(prefix + word + ending)
    assert not is_stop(prefix + word + " the timer")


def test_pause_resume_and_browser_back():
    async def run():
        session = Session(Config())
        session.stop = AsyncMock()
        session.label = AsyncMock()
        session.start_instant = lambda text, intent, *args, **kwargs: intent
        await session.start("ruko", user=True)
        session.stop.assert_awaited_once()
        assert await session.start("scroll", user=True) is None
        await session.start("continue", user=True)
        assert not session.voice_paused
        session.state["frontmost_app"] = "chrome.exe"
        assert (await session.start("wapas jao", user=True)).kind == "press"

    asyncio.run(run())


@pytest.mark.parametrize("hz", [110, 220, 330, 440, 880])
@pytest.mark.parametrize("gain", [0, .005, .01, .03, .06])
@pytest.mark.parametrize("voice", ["en_stop", "en_open_type"])
def test_voice_remains_above_silence_gate_with_background_tones(hz, gain, voice):
    from array import array
    from math import sin, tau
    import wave
    from freefall.audio.utterance import heard_speech

    with wave.open(str(Path(__file__).parent / "fixtures" / "voice" / (voice + ".wav"))) as wav:
        rate = wav.getframerate()
        audio = array("h", wav.readframes(wav.getnframes()))
    mixed = array("h", (max(-32768, min(32767, int(sample + gain * 32767 * sin(tau * hz * i / rate))))
                        for i, sample in enumerate(audio)))
    assert heard_speech(mixed.tobytes(), rate)


def test_live_retry_new_id_waits_for_more_speech():
    async def run():
        session = Session(Config())
        agent = LiveAgent(session, FakeLiveBackend(), None, None)
        agent.tool_act = AsyncMock(return_value={"ok": True})
        agent._reply = AsyncMock()
        session.emit = AsyncMock()
        for i in range(3):
            if i == 2:
                await agent._on_event(LiveEvent("transcript_in", text="press tab", final=True))
            await agent._tool(LiveEvent("tool_call", name="act", call_id=str(i), args={"lines": ["press tab"]}))
            await agent._on_event(LiveEvent("turn_complete"))
            assert agent.tool_act.await_count == (2 if i == 2 else 1)
    asyncio.run(run())


def windows_agent():
    session = Session(Config())
    session.platform = "windows"
    session.mode = "drive"
    session.emit = AsyncMock()
    session.ring.push(Frame(b"before", 800, 600, 0))
    session.live_act = AsyncMock(return_value=["scroll 400 300 0 120 (ok)"])
    agent = LiveAgent(session, FakeLiveBackend(), None, AsyncMock())
    agent._reply = AsyncMock()
    return session, agent


def test_local_scroll_checks_screen_but_never_replays():
    async def run():
        session, agent = windows_agent()
        event = LiveEvent("tool_call", name="act", args={"lines": ["scroll 5 2 0 500"]})
        task = asyncio.create_task(agent._tool(event, "scroll"))
        await asyncio.sleep(0.02)
        assert not task.done()
        session.ring.push(Frame(b"old", 800, 600, session.clock.now(), changed=False))
        await asyncio.sleep(0.02)
        assert not task.done()
        session.ring.push(Frame(b"next", 800, 600, session.clock.now(), changed=True))
        await asyncio.wait_for(task, timeout=1)
        assert agent._reply.await_args.args[-1]["ok"]
        await agent._tool(event, "scroll")
        session.live_act.assert_awaited_once_with(["scroll 400 300 0 120"])
        for raw in ["scroll 400 300 0 120", "move 400 300", "click 400 300"]:
            assert not (await agent.tool_act([raw]))["ok"]
        assert session.live_act.await_count == 1
    asyncio.run(run())


def test_stale_frame_does_not_confirm_or_continue_action():
    async def run():
        session, agent = windows_agent()
        session.ring.wait_for = AsyncMock(return_value=None)
        session.live_act.return_value = ['open "Chrome" (ok)']
        outcome = await agent.tool_act(['open "Chrome"', 'type "wrong window"'])
        assert not outcome["ok"] and "unconfirmed" in outcome["error"]
        session.live_act.assert_awaited_once_with(['open "Chrome"'])
        assert not (await agent.tool_check())["ok"]
        session.ring.push(Frame(b"private", 800, 600, session.clock.now()))
        session.frames_held = "private"
        agent.last_act_t = None
        assert not (await agent.tool_check())["ok"]
        agent.decider.decide.assert_not_awaited()
    asyncio.run(run())


def test_interrupted_live_batch_stops_before_second_line():
    async def run():
        session, agent = windows_agent()
        session.auto_scrolling = True
        first = asyncio.Event()
        async def post(lines):
            first.set()
            return ["press tab (ok)"]
        session.live_act.side_effect = post
        await agent._on_event(LiveEvent("tool_call", name="act", call_id="a",
                                       args={"lines": ["press tab", "press enter"]}))
        await asyncio.wait_for(first.wait(), timeout=1)
        await agent._on_event(LiveEvent("interrupted"))
        await asyncio.gather(*agent.tasks, return_exceptions=True)
        assert not session.auto_scrolling
        session.live_act.assert_awaited_once_with(["press tab"])
        assert not session.acting
    asyncio.run(run())


def test_flare_stop_is_a_whole_command():
    assert is_stop("Flare, bas!")
    assert is_stop("stop please Flare")
    assert not is_stop("search for Flare stop")


def test_intelligence_driven_search_and_zero_second_icon_hint():
    async def run():
        session, agent = windows_agent()
        # Searches are NOT hijacked into silent URL opens — the model acts visibly!
        agent.tool_act = AsyncMock(return_value={"ok": True})
        lines = ['click @"Ask Google"', 'type "gold price in Pakistan"', 'press enter']
        await agent._tool(LiveEvent("tool_call", name="act", call_id="s1", args={"lines": lines}), "search gold price in Pakistan")
        agent.tool_act.assert_awaited_once_with(lines=lines)

        # Zero-second [X Y] visual hint resolves textless icons immediately
        resolved, err = await agent._resolve_line('click @"Voice message" [950 950]')
        assert err is None and resolved == "click 760 570", (resolved, err)

        # UIA context stripping + synonyms match WhatsApp voice button locally
        cands = [{"role": "button", "title": "Record voice message", "x": 740, "y": 540, "w": 40, "h": 40}]
        m = match_ax("voice mic button in bottom right", cands)
        assert m and m[0]["title"] == "Record voice message"

        # New voice activity resets direct_handled so consecutive commands never drop
        agent.direct_handled = True
        agent.handled_actions.add("old")
        await agent._on_event(LiveEvent("activity", active=True))
        assert not agent.direct_handled and not agent.handled_actions
    asyncio.run(run())


def test_duplicate_tool_string_and_array_are_one_action():
    async def run():
        session, agent = windows_agent()
        agent.tool_act = AsyncMock(return_value={"ok": True})
        for lines in ['type "hello"\npress enter', ['type "hello"', 'press enter ']]:
            await agent._tool(LiveEvent("tool_call", name="act", args={"lines": lines}), "type and submit")
        agent.tool_act.assert_awaited_once()
    asyncio.run(run())
