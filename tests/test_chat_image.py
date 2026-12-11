"""Offline tests for the chat-mode image driver's decision logic (no real AX)."""
from __future__ import annotations

import unittest
from unittest import mock

import test_bridge  # noqa: F401  (puts the scripts directory on sys.path)
import chat_image as ci


class FakeBr:
    def __init__(self, script):
        self.script = script  # list of (busy, cards, reply) per poll
        self.i = 0

    def step(self):
        return self.script[min(self.i, len(self.script) - 1)]

    def _has_stop_button(self, _win):
        return self.step()[0]

    def poll_conversation(self, _pid):
        return {"text": self.step()[2]}

    def get_window_title(self, _pid):
        return "chat"


class FakeDriver(ci.ChatImageDriver):
    def _app(self):
        return 1

    def _main(self, _app):
        return 2

    def _release(self, *_els):
        pass

    def _card_indices(self, _root):
        cards = self.br.step()[1]
        self.br.i += 1
        return cards


class Clock:
    def __init__(self):
        self.t = 0.0

    def monotonic(self):
        return self.t

    def sleep(self, s):
        self.t += s


def run_wait(script, timeout=600.0, prompt="draw a cat"):
    br = FakeBr(script)
    drv = FakeDriver(br, 1)
    drv.prompt_head = prompt[:24]
    drv.prompt_lines = {prompt}
    clock = Clock()
    with mock.patch.object(ci.time, "monotonic", clock.monotonic), mock.patch.object(ci.time, "sleep", clock.sleep):
        return drv.wait_cards(timeout), clock.t


class CardIdTests(unittest.TestCase):
    def test_plain_and_focused_ids(self):
        self.assertEqual(ci.CARD_ID_RE.match("tab_stop_rich_image_card_0").group(1), "0")
        focused = "tab_stop_rich_image_card_3-tab_stop_rich_image_primary_edit-tab_stop_rich_image_more_options"
        self.assertEqual(ci.CARD_ID_RE.match(focused).group(1), "3")
        self.assertIsNone(ci.CARD_ID_RE.match("tab_stop_rich_image_card_x"))
        self.assertIsNone(ci.CARD_ID_RE.match("tab_stop_rich_image_card_12abc"))


class WaitCardsTests(unittest.TestCase):
    def test_idle_without_reply_keeps_waiting_for_late_card(self):
        # Stop button gone and nothing written for 40 s, then the card shows up.
        script = [(True, [], "draw a cat")] * 5 + [(False, [], "draw a cat")] * 20 + [(False, [0], "draw a cat\nHere it is")] * 5
        (cards, _reply), _t = run_wait(script)
        self.assertEqual(cards, [0])

    def test_reply_text_then_late_card_is_not_text_only(self):
        # The failure seen in production: reply text done, image card 30 s later.
        script = [(True, [], "")] * 5 + [(False, [], "draw a cat\n已为你生成原图：")] * 15 + [(False, [0], "x")] * 5
        (cards, _reply), _t = run_wait(script)
        self.assertEqual(cards, [0])

    def test_text_only_after_reply_stands_still(self):
        script = [(True, [], "")] * 3 + [(False, [], "draw a cat\nI can't make that image.")] * 100
        (cards, reply), t = run_wait(script)
        self.assertEqual(cards, [])
        self.assertEqual(reply, "I can't make that image.")
        self.assertGreaterEqual(t, ci.TEXT_ONLY_IDLE_S)

    def test_changing_reply_resets_idle_clock(self):
        script = [(False, [], f"draw a cat\nline {i}") for i in range(40)] + [(False, [1, 0], "done")] * 4
        (cards, _reply), _t = run_wait(script)
        self.assertEqual(cards, [1, 0])

    def test_timeout_raises_with_reply(self):
        with self.assertRaises(ci.ImageJobError) as cm:
            run_wait([(True, [], "")], timeout=10)
        self.assertEqual(cm.exception.code, "image_wait_timeout")


class ReplyTextTests(unittest.TestCase):
    def test_prompt_lines_are_removed(self):
        prompt = "第一行镜头\n第二行画风\n参考图按附图顺序：\n1. 角色"
        br = FakeBr([(False, [], "移除工具\n" + prompt + "\n已为你生成原图：")])
        drv = FakeDriver(br, 1)
        drv.prompt_head = prompt.splitlines()[0][:24]
        drv.prompt_lines = {ln.strip() for ln in prompt.splitlines()}
        self.assertEqual(drv.reply_text(), "已为你生成原图：")


if __name__ == "__main__":
    unittest.main()
