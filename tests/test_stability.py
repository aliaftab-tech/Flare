"""Offline checks for generic tool execution, message-send confirmation,
voice interruption safety, and stale-frame protection."""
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
    session.ring.push(Frame(b"before", 800, 600, 0, seq=1))
    session.live_act = AsyncMock(return_value=["scroll 400 300 0 120 (ok)"])
    agent = LiveAgent(session, FakeLiveBackend(), None, AsyncMock())
    agent._reply = AsyncMock()
    return session, agent


def test_generic_tools_execute_and_confirm_message_sends():
    async def run():
        session, agent = windows_agent()
        session.request = AsyncMock(return_value=False)  # user denies send
        session.label = AsyncMock()

        # 1. Message send click MUST ask confirmation; if denied, never clicks!
        res = await agent.tool_click(target="Send", x=950, y=950, sends_message=True)
        assert not res["ok"] and res.get("denied") is True
        session.request.assert_awaited_once()
        session.live_act.assert_not_awaited()

        # 2. Message type_text(submit=True, sends_message=True) types draft, asks confirm, skips Enter on deny!
        session.request.reset_mock()
        session.live_act = AsyncMock(return_value=['type "hello" (ok)'])
        async def push_after_type(lines):
            session.ring.push(Frame(b"typed", 800, 600, session.clock.now() + 0.01, seq=2, changed=True))
            return [lines[0] + " (ok)"]
        session.live_act.side_effect = push_after_type
        res2 = await agent.tool_type_text(text="hello", submit=True, sends_message=True)
        assert not res2["ok"] and res2.get("denied") is True and res2.get("draft_typed") is True
        session.live_act.assert_awaited_once_with(['type "hello"'])
        session.request.assert_awaited_once()

        # 3. Generic click(x, y) executes and pushes fresh screen state!
        session.live_act.reset_mock()
        async def push_after_click(lines):
            session.ring.push(Frame(b"clicked", 800, 600, session.clock.now() + 0.02, seq=3, changed=True))
            return [lines[0] + " (ok)"]
        session.live_act.side_effect = push_after_click
        res3 = await agent.tool_click(target="Search", x=500, y=200)
        assert res3["ok"] and res3["frame_seq"] == 3 and res3["screen_changed"] is True
        session.live_act.assert_awaited_once_with(["click 400 120"])

        # 4. Generic scroll tool executes cleanly at normalized coordinates
        session.live_act.reset_mock()
        async def push_after_scroll(lines):
            session.ring.push(Frame(b"scrolled", 800, 600, session.clock.now() + 0.03, seq=4, changed=True))
            return [lines[0] + " (ok)"]
        session.live_act.side_effect = push_after_scroll
        res4 = await agent.tool_scroll(direction="down", amount=2, x=500, y=500)
        assert res4["ok"] and res4["frame_seq"] == 4
        session.live_act.assert_awaited_once_with(["scroll 400 300 0 240"])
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


def test_fuzzy_ocr_and_voice_turn_reset():
    async def run():
        session, agent = windows_agent()
        cands = [{"role": "text", "title": "Ahsan", "x": 120, "y": 360, "w": 80, "h": 24}]
        m = match_ax("Ehsan chat", cands)
        assert m and m[0]["title"] == "Ahsan"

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


def test_reliability_scenarios_minimize_scroll_focus_memory_and_stop():
    from io import BytesIO
    from PIL import Image, ImageDraw

    def jpeg_bytes(draw_box=False):
        im = Image.new("RGB", (320, 200), (240, 240, 245))
        if draw_box:
            ImageDraw.Draw(im).rectangle([40, 40, 200, 140], fill=(30, 120, 220))
        buf = BytesIO()
        im.save(buf, "JPEG", quality=75)
        return buf.getvalue()

    async def run():
        session, agent = windows_agent()
        f0 = jpeg_bytes(False)
        f1 = jpeg_bytes(True)
        session.ring.push(Frame(f0, 800, 600, 0.0, seq=1, changed=True))

        # 1. Minimize uses generic OS window:minimize directive (never Win+Down!)
        async def push_changed(lines):
            session.ring.push(Frame(f1, 800, 600, session.clock.now() + 0.01, seq=session.ring.seq + 1, changed=True))
            return [lines[0] + " (ok)"]
        session.live_act.side_effect = push_changed
        r_min = await agent.tool_manage_window(action="minimize", target="Notepad")
        assert r_min["ok"] and r_min["screen_changed"] is True
        session.live_act.assert_awaited_with(['open "__win_minimize__ Notepad"'])

        # 2. Controlled scroll clamps excessive amount & interim "stop" halts auto_scrolling immediately!
        session.live_act.reset_mock()
        r_scr = await agent.tool_scroll(direction="down", amount=99, x=500, y=500)
        assert r_scr["ok"]
        session.live_act.assert_awaited_with(["scroll 400 300 0 960"])  # clamped to max 8 notches (8*120)

        session.auto_scrolling = True
        session.stop_auto_scroll = AsyncMock()
        await agent._on_event(LiveEvent("transcript_in", text="stop", final=False))
        session.stop_auto_scroll.assert_awaited_once()

        # 3. Mouse-first focus-before-typing: type_text with target+(x,y) visibly clicks BEFORE typing!
        session.live_act.reset_mock()
        posted = []
        async def record_lines(lines):
            posted.extend(lines)
            session.ring.push(Frame(f1, 800, 600, session.clock.now() + 0.02, seq=session.ring.seq + 1, changed=True))
            return [lines[0] + " (ok)"]
        session.live_act.side_effect = record_lines
        r_type = await agent.tool_type_text(text="gold price", target="Search", x=500, y=200, submit=True)
        assert r_type["ok"] and r_type.get("focused_target") == "Search"
        assert posted == ["click 400 120", 'type "gold price"', "press enter"], posted

        # 4. Anti-repeat guard on generic tools + unchanged-screen recovery hint!
        await agent._on_event(LiveEvent("activity", active=True))
        session.ring.push(Frame(f0, 800, 600, session.clock.now() + 0.03, seq=session.ring.seq + 1, changed=False))
        async def push_identical(lines):
            session.ring.push(Frame(f0, 800, 600, session.clock.now() + 0.04, seq=session.ring.seq + 1, changed=False))
            return [lines[0] + " (ok)"]
        session.live_act.side_effect = push_identical
        await agent._tool(LiveEvent("tool_call", name="click", call_id="c1", args={"target": "Btn", "x": 100, "y": 100}))
        first_reply = agent._reply.await_args.args[-1]
        assert first_reply["screen_changed"] is False
        # Exact same click in the same turn is suppressed instead of repeating!
        await agent._tool(LiveEvent("tool_call", name="click", call_id="c2", args={"target": "Btn", "x": 100, "y": 100}))
        dup_reply = agent._reply.await_args.args[-1]
        assert dup_reply.get("duplicate_suppressed") is True and dup_reply.get("recent_steps")
        # Second distinct unchanged click triggers recovery_hint!
        await agent._tool(LiveEvent("tool_call", name="click", call_id="c3", args={"target": "Btn2", "x": 120, "y": 100}))
        rec_reply = agent._reply.await_args.args[-1]
        assert "recovery_hint" in rec_reply

    asyncio.run(run())


def test_regression_window_close_spotify_maximize_whatsapp_tabs_chat_and_privacy():
    from io import BytesIO
    from PIL import Image, ImageDraw
    from freefall.live.resolve import Resolver

    def make_jpeg(color=(240, 240, 245), box=False):
        im = Image.new("RGB", (320, 200), color)
        if box:
            ImageDraw.Draw(im).rectangle([20, 20, 260, 160], fill=(40, 130, 220))
        buf = BytesIO()
        im.save(buf, "JPEG", quality=75)
        return buf.getvalue()

    async def run():
        session, agent = windows_agent()
        f0 = make_jpeg()
        f1 = make_jpeg(box=True)
        f2 = make_jpeg(color=(35, 45, 65), box=True)
        frames = [f1, f2, f0, f1, f2]
        session.ring.push(Frame(f0, 1920, 1080, 0.0, seq=1, changed=True))

        async def ok_changed(lines):
            nxt = frames.pop(0) if frames else f2
            session.ring.push(Frame(nxt, 1920, 1080, session.clock.now() + 0.01, seq=session.ring.seq + 1, changed=True))
            return [lines[0] + " (ok)"]
        session.live_act.side_effect = ok_changed

        # 1. Exact Spotify close & WhatsApp maximize directives
        r_close = await agent.tool_manage_window(action="close", target="Spotify")
        assert r_close["ok"] and r_close["screen_changed"] is True
        session.live_act.assert_awaited_with(['open "__win_close__ Spotify"'])

        r_max = await agent.tool_manage_window(action="maximize", target="WhatsApp")
        assert r_max["ok"] and r_max["screen_changed"] is True
        session.live_act.assert_awaited_with(['open "__win_maximize__ WhatsApp"'])

        # 2. Chrome tab open / switch / close without permission prompts
        for tab_act in ("new", "next", "close"):
            r_tab = await agent.tool_manage_tab(action=tab_act)
            assert r_tab["ok"]
            session.live_act.assert_awaited_with([f'open "__tab_{tab_act}__"'])

        # 3. ZiDi RaJPuT chat: hint_px selects sidebar row (y=520), NEVER top chat header (y=55)!
        cands = [
            {"role": "text", "title": "ZiDi RaJPuT", "x": 520, "y": 40, "w": 160, "h": 30},   # top chat header (opens contact info!)
            {"role": "text", "title": "ZiDi RaJPuT", "x": 90, "y": 505, "w": 150, "h": 30},   # left sidebar chat row
            {"role": "text", "title": "New Home", "x": 60, "y": 180, "w": 120, "h": 28},      # YouTube Home sidebar
        ]
        m_chat = match_ax("ZiDi RaJPuT", cands, hint_px=(160, 520), frame_size=(1920, 1080))
        assert m_chat and m_chat[0]["y"] == 505, m_chat

        # 4. "New tab" at top tab bar (1200, 18) NEVER false-snaps to far-away YouTube "New Home" (60, 180)!
        m_tab = match_ax("New tab", cands, hint_px=(1200, 18), frame_size=(1920, 1080))
        assert m_tab is None, m_tab

        # Full resolver fallback uses visual (1200, 18) cleanly when OCR rejects far-away false snap!
        async def fake_ax():
            return cands
        agent.resolver = Resolver(fake_ax, None, session.ring.newest, ring=session.ring)
        found_tab, err_tab = await agent._resolve_point("New tab", x=625, y=17)
        assert err_tab is None and found_tab and found_tab.via == "vision-xy" and abs(found_tab.x - 1200) <= 2

        # 5. Privacy hygiene: typed secret/message text is redacted in agent.trace and metrics.tool_calls!
        await agent._on_event(LiveEvent("activity", active=True))
        await agent._tool(LiveEvent("tool_call", name="type_text", call_id="p1", args={"text": "super-secret-msg"}))
        assert "super-secret-msg" not in str(agent.trace)
        assert "super-secret-msg" not in str(agent.metrics.tool_calls)

    asyncio.run(run())


