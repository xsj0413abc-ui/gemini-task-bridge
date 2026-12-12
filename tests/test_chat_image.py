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

    def is_frontmost(self, _pid):
        return False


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


class BackgroundTests(unittest.TestCase):
    def setUp(self):
        self.br = mock.Mock()
        self.br.is_frontmost.return_value = False
        self.drv = ci.ChatImageDriver(self.br, 123)

    def test_user_switches_to_gemini_before_new_chat_or_send(self):
        self.br.is_frontmost.return_value = True
        for step in (self.drv.start, lambda: self.drv._press(7)):
            with self.assertRaisesRegex(ci.ImageJobError, "gemini_in_use"):
                step()
        self.br.press_new_chat.assert_not_called()
        self.br.perform_action.assert_not_called()

    def test_card_menu_uses_trigger_host_even_on_modal_timeout(self):
        self.br._copy_attr.return_value = 3
        self.br._get_str.side_effect = lambda el, attr: {
            (3, "AXSubrole"): "AXHostingView", (4, "AXRole"): "AXMenu",
            (5, "AXRole"): "AXMenuItem", (5, "AXTitle"): "Save image…",
        }.get((el, attr), "")
        self.br.perform_action.side_effect = [-25204, 0]
        with mock.patch.object(self.drv, "_children", side_effect=[[], [4], [5]]), \
                mock.patch.object(self.drv, "_menu_item", side_effect=AssertionError("full scan")):
            self.drv._choose_menu(1, 2, ci.SAVE_IMAGE_PREFIXES, "save_menu_not_found", context=True)
        self.assertEqual(self.br.perform_action.call_args_list, [mock.call(2, "AXShowMenu"), mock.call(5, "AXPress")])
        self.assertLess(self.br.ax.AXUIElementSetMessagingTimeout.call_args_list[0].args[1], 0.05)

    def test_menu_uses_legacy_lookup_if_host_is_missing(self):
        self.br._copy_attr.return_value = None
        self.br.perform_action.return_value = 0
        with mock.patch.object(self.drv, "_menu_item", side_effect=[None, 9]):
            self.drv._choose_menu(1, 2, ci.FILE_ITEM_TITLES, "attach_menu_item_not_found")
        self.assertEqual(self.br.perform_action.call_args_list, [mock.call(2, "AXPress"), mock.call(9, "AXPress")])

    def test_existing_menu_or_panel_is_never_claimed(self):
        with mock.patch.object(self.drv, "_menu_host", return_value=3), \
                mock.patch.object(self.drv, "_local_menu_item", return_value=5), \
                self.assertRaisesRegex(ci.ImageJobError, "gemini_in_use"):
            self.drv._choose_menu(1, 2, ci.SAVE_IMAGE_PREFIXES, "save_menu_not_found", context=True)
        trigger = mock.Mock()
        with mock.patch.object(self.drv, "_window_present", return_value=True), \
                self.assertRaisesRegex(ci.ImageJobError, "gemini_in_use"):
            with self.drv._file_panel(1, "open-panel", trigger):
                self.fail("used an existing panel")
        trigger.assert_not_called()
        self.br.perform_action.assert_not_called()

    def test_draft_changed_while_uploading_prevents_send(self):
        self.br._app_el.return_value = 1
        self.br._find_main_window.return_value = 2
        self.br._find_composer.return_value = 3
        self.br.ax.AXUIElementSetAttributeValue.return_value = 0
        self.br._get_str.side_effect = ["", "draw", "draw someone else's idea"]
        with mock.patch.object(self.drv, "_find", return_value=4), \
                self.assertRaisesRegex(ci.ImageJobError, "gemini_in_use"):
            self.drv.submit("draw", None)
        self.br.perform_action.assert_not_called()

    def test_panel_move_restores_previous_accessibility_setting_on_failure(self):
        self.br._get_bool.return_value = True
        self.br._attr.side_effect = lambda attr: attr
        self.br._k_false, self.br._k_true = 40, 41
        self.br.ax.AXValueCreate.return_value = 32
        setter = self.br.ax.AXUIElementSetAttributeValue
        setter.side_effect = [-25208, OSError("closed panel"), -25208]
        self.drv._tuck(99, 2)
        self.assertEqual(setter.call_args_list, [
            mock.call(99, "AXEnhancedUserInterface", 40),
            mock.call(2, "AXPosition", 32),
            mock.call(99, "AXEnhancedUserInterface", 41),
        ])
        self.br.cf.CFRelease.assert_called_once_with(32)

    def test_only_rehide_after_our_panel_closes_while_still_in_background(self):
        self.br.is_hidden.return_value = False
        with mock.patch.object(self.drv, "_window_present", side_effect=[True, False]):
            self.drv._restore_hidden(9, True, "open-panel")
        self.br.set_hidden.assert_called_once_with(123, True)
        self.br.set_hidden.reset_mock()
        self.drv._restore_hidden(9, False, "save-panel")
        self.br.is_frontmost.return_value = True
        self.drv._restore_hidden(9, True, "open-panel")
        self.drv._cancel_panel(9)
        self.br.set_hidden.assert_not_called()
        self.br.perform_action.assert_not_called()

    def test_return_to_same_chat_after_user_briefly_opens_gemini(self):
        br = FakeBr([(False, [0], "done")])
        br.is_frontmost = mock.Mock(side_effect=[False, True, False, False, False, False])
        clock = Clock()
        with mock.patch.object(ci, "time", clock):
            self.assertEqual(FakeDriver(br, 1).wait_cards(30)[0], [0])
        self.assertGreaterEqual(clock.t, 6)

    def test_user_switched_to_a_different_chat_while_waiting(self):
        br = FakeBr([(False, [0], "x")])
        br.is_frontmost = mock.Mock(side_effect=[False, True, False, False])
        br.get_window_title = mock.Mock(side_effect=["ours", "someone else's"])
        with mock.patch.object(ci, "time", Clock()), self.assertRaisesRegex(ci.ImageJobError, "gemini_in_use"):
            FakeDriver(br, 1).wait_cards(30)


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
