"""Chat-mode image generation in Gemini.app, driven only through Accessibility.

Flow (all background, nothing is activated and the clipboard is untouched):
new chat -> Chat mode -> Attach -> "Create image" -> attach reference files through
the open panel -> set the prompt -> pick an aspect ratio -> submit -> wait for image
cards -> card menu "Save image..." -> save panel into Downloads -> caller moves files.

Python 3.9+ standard library only.
"""
from __future__ import annotations

from pathlib import Path
import time
from typing import Any, Callable, Iterable

IMAGE_TOOL_TITLES = ("生成图片", "Create image", "Create images", "Create an image")
FILE_ITEM_TITLES = ("文件", "Files", "File", "Upload files")
ATTACH_DESCS = ("附加", "Attach", "Add files and tools")
REMOVE_TOOL_DESCS = ("移除工具", "Remove tool")
ASPECT_DESCS = ("图片宽高比", "Image aspect ratio", "Aspect ratio")
SAVE_IMAGE_PREFIXES = ("保存图片", "Save image", "Save Image")
DOWNLOADS_LABELS = ("下载", "Downloads")
SIDEBAR_DESCS = ("边栏", "Sidebar")
OPEN_TITLES = ("打开", "Open")
ATTACHMENT_PREVIEW_DESCS = ("Preview attachment", "预览附件")
CHAT_MODE_ID = "chat-input-mode-ask"
CARD_PREFIX = "tab_stop_rich_image_card_"
ASPECTS = ("1:1", "9:16", "3:4", "4:3", "16:9")
DOWNLOADS = Path.home() / "Downloads"


class ImageJobError(Exception):
    """A failed step. str(exc) is a short code such as ``image_tool_not_found``."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


def _wait(fn: Callable[[], Any], timeout: float, step: float = 0.25) -> Any:
    deadline = time.monotonic() + timeout
    while True:
        value = fn()
        if value or time.monotonic() >= deadline:
            return value
        time.sleep(step)


class ChatImageDriver:
    """Uses a MacOSAXBridge instance (``br``) for raw AX calls."""

    def __init__(self, br: Any, pid: int, log: Callable[[str], None] | None = None) -> None:
        self.br = br
        self.pid = pid
        self.log = log or (lambda _msg: None)
        self.prompt_head = ""

    # ---------- small AX helpers ----------
    def _s(self, el: int, attr: str) -> str:
        return self.br._get_str(el, attr)

    def _app(self) -> int:
        return self.br._app_el(self.pid, 3.0)

    def _release(self, *els: int | None) -> None:
        for el in els:
            if el:
                self.br.cf.CFRelease(el)

    def _find(self, root: int, pred: Callable[[int, str], bool], depth: int = 40,
              nodes: int = 6000, skip_menubar: bool = False) -> int | None:
        """First matching descendant (retained). Walks the whole tree, optionally skipping the menu bar."""
        br, found = self.br, [None]
        arr_tid = br.cf.CFArrayGetTypeID()
        count = [0]

        def rec(el: int, d: int) -> bool:
            if d > depth or count[0] >= nodes:
                return False
            count[0] += 1
            role = self._s(el, "AXRole")
            if skip_menubar and role == "AXMenuBar":
                return False
            if pred(el, role):
                br.cf.CFRetain(el)
                found[0] = el
                return True
            ch = br._copy_attr(el, "AXChildren")
            if not ch:
                return False
            try:
                if br.cf.CFGetTypeID(ch) != arr_tid:
                    return False
                for i in range(min(int(br.cf.CFArrayGetCount(ch)), 300)):
                    if rec(int(br.cf.CFArrayGetValueAtIndex(ch, i)), d + 1):
                        return True
            finally:
                br.cf.CFRelease(ch)
            return False

        rec(root, 0)
        return found[0]

    def _all(self, root: int, pred: Callable[[int, str], bool], depth: int = 40, nodes: int = 6000) -> list[int]:
        """All matching descendants (retained), in tree order."""
        out: list[int] = []

        def visit(el: int, role: str) -> bool:
            if pred(el, role):
                self.br.cf.CFRetain(el)
                out.append(el)
            return False

        self._find(root, visit, depth=depth, nodes=nodes, skip_menubar=True)
        return out

    def _press(self, el: int, action: str = "AXPress") -> None:
        if self.br.perform_action(el, action) != 0:
            raise ImageJobError("ax_press_failed", action)

    def _button(self, root: int, descs: Iterable[str]) -> int | None:
        names = tuple(descs)
        return self._find(root, lambda el, r: r == "AXButton" and (
            self._s(el, "AXDescription").strip() in names or self._s(el, "AXTitle").strip() in names),
            skip_menubar=True)

    def _menu_item(self, app: int, titles: Iterable[str], prefix: bool = False) -> int | None:
        names = tuple(titles)

        def match(el: int, r: str) -> bool:
            if r != "AXMenuItem":
                return False
            t = self._s(el, "AXTitle").strip()
            return t.startswith(names) if prefix else t in names

        return self._find(app, match, skip_menubar=True)

    def _window(self, app: int, ident: str) -> int | None:
        return self._find(app, lambda el, r: r == "AXWindow" and self._s(el, "AXIdentifier") == ident, depth=1)

    def _main(self, app: int) -> int:
        win = self.br._find_main_window(app)
        if not win:
            raise ImageJobError("no_main_window")
        return win

    def _rows(self, outline: int) -> list[int]:
        cf = self.br.cf
        ref = self.br._copy_attr(outline, "AXRows")
        if not ref:
            return []
        try:
            rows = [int(cf.CFArrayGetValueAtIndex(ref, i)) for i in range(int(cf.CFArrayGetCount(ref)))]
            for r in rows:
                cf.CFRetain(r)
            return rows
        finally:
            cf.CFRelease(ref)

    def _row_texts(self, row: int) -> list[str]:
        return self.br._collect_texts(row, max_depth=4)

    def _select_row(self, outline: int, text: str) -> bool:
        rows = self._rows(outline)
        try:
            for r in rows:
                if text in self._row_texts(r):
                    return self.br.ax.AXUIElementSetAttributeValue(r, self.br._attr("AXSelected"), self.br._k_true) == 0
            return False
        finally:
            self._release(*rows)

    def _outline(self, root: int, *names: str) -> int | None:
        return self._find(root, lambda el, r: r == "AXOutline" and (
            self._s(el, "AXDescription") in names or self._s(el, "AXIdentifier") in names))

    def _cancel_panels(self, app: int) -> None:
        for ident in ("open-panel", "save-panel"):
            w = self._window(app, ident)
            if w:
                try:
                    btn = self._find(w, lambda el, r: self._s(el, "AXIdentifier") == "CancelButton")
                    if btn:
                        self.br.perform_action(btn, "AXPress")
                        self._release(btn)
                finally:
                    self._release(w)

    def _count(self, root: int, pred: Callable[[int, str], bool]) -> int:
        els = self._all(root, pred)
        self._release(*els)
        return len(els)

    # ---------- steps ----------
    def start(self) -> None:
        ok, _ = self.br.ensure_main_window_silent(self.pid)
        if not ok:
            raise ImageJobError("no_main_window")
        if not self.br.press_new_chat(self.pid, timeout_s=4.0):
            raise ImageJobError("new_chat_failed")
        app = self._app()
        try:
            win = self._main(app)
            try:
                mode = _wait(lambda: self._find(win, lambda el, r: self._s(el, "AXIdentifier") == CHAT_MODE_ID), 4)
                if mode:
                    try:
                        if not self.br._get_bool(mode, "AXSelected", False):
                            self._press(mode)
                    finally:
                        self._release(mode)
                if not self._has_image_tool(win):
                    self._choose_attach_item(app, win, IMAGE_TOOL_TITLES)
                    if not _wait(lambda: self._has_image_tool(win), 5):
                        raise ImageJobError("image_tool_not_found")
            finally:
                self._release(win)
        finally:
            self._release(app)

    def _has_image_tool(self, win: int) -> bool:
        el = self._button(win, REMOVE_TOOL_DESCS)
        self._release(el)
        return el is not None

    def _choose_attach_item(self, app: int, win: int, titles: tuple[str, ...]) -> None:
        attach = self._button(win, ATTACH_DESCS)
        if not attach:
            raise ImageJobError("attach_button_not_found")
        try:
            item = None
            for attempt in range(2):
                item = self._menu_item(app, titles)  # menu may already be open
                if item:
                    break
                self._press(attach)
                item = _wait(lambda: self._menu_item(app, titles), 3 + 2 * attempt)
                if item:
                    break
            if not item:
                raise ImageJobError("attach_menu_item_not_found", titles[0])
            try:
                self._press(item)
            finally:
                self._release(item)
        finally:
            self._release(attach)

    def attach(self, staged: Path) -> None:
        """Attach a file that sits directly in ~/Downloads via the open panel."""
        app = self._app()
        try:
            win = self._main(app)
            try:
                pred = lambda el, r: r == "AXButton" and self._s(el, "AXDescription") in ATTACHMENT_PREVIEW_DESCS
                before = self._count(win, pred)
                self._choose_attach_item(app, win, FILE_ITEM_TITLES)
                panel = _wait(lambda: self._window(app, "open-panel"), 8)
                if not panel:
                    raise ImageJobError("file_panel_not_opened")
                try:
                    side = self._outline(panel, *SIDEBAR_DESCS)
                    if not side:
                        raise ImageJobError("file_panel_sidebar_not_found")
                    try:
                        if not any(self._select_row(side, label) for label in DOWNLOADS_LABELS):
                            raise ImageJobError("file_panel_downloads_not_found")
                    finally:
                        self._release(side)

                    def pick() -> bool:
                        lv = self._outline(panel, "ListView", "列表视图", "list view")
                        if not lv:
                            return False
                        try:
                            return self._select_row(lv, staged.name)
                        finally:
                            self._release(lv)

                    if not _wait(pick, 8, 0.4):
                        raise ImageJobError("file_panel_file_not_found", staged.name)
                    time.sleep(0.4)
                    open_btn = self._find(panel, lambda el, r: r == "AXButton" and (
                        self._s(el, "AXIdentifier") == "OKButton" or self._s(el, "AXTitle") in OPEN_TITLES))
                    if not open_btn or not _wait(lambda: self.br._get_bool(open_btn, "AXEnabled", False), 3):
                        raise ImageJobError("file_panel_open_disabled")
                    try:
                        self._press(open_btn)
                    finally:
                        self._release(open_btn)
                finally:
                    self._release(panel)
                if not _wait(lambda: self._count(win, pred) > before, 20, 0.5):
                    raise ImageJobError("ref_attach_failed", staged.name)
            finally:
                self._release(win)
        except ImageJobError:
            self._cancel_panels(app)
            raise
        finally:
            self._release(app)

    def submit(self, prompt: str, aspect: str | None, upload_wait: float = 90.0) -> None:
        self.prompt_head = prompt.strip().splitlines()[0][:24]
        app = self._app()
        try:
            win = self._main(app)
            try:
                ta = self.br._find_composer(win)
                if not ta:
                    raise ImageJobError("composer_not_found")
                try:
                    cf_text = self.br._cfstr(prompt)
                    try:
                        err = self.br.ax.AXUIElementSetAttributeValue(ta, self.br._attr("AXValue"), cf_text)
                    finally:
                        self.br.cf.CFRelease(cf_text)
                    if err != 0 or not self._s(ta, "AXValue").startswith(prompt[:32]):
                        raise ImageJobError("prompt_set_failed")
                finally:
                    self._release(ta)
                if aspect:
                    self._set_aspect(app, win, aspect)
                send = _wait(lambda: self._find(win, self.br._is_send_button, depth=20), upload_wait, 0.5)
                if not send:
                    raise ImageJobError("send_button_disabled")
                try:
                    self._press(send)
                finally:
                    self._release(send)

                def started() -> bool:
                    if self.br._has_stop_button(win):
                        return True
                    ta2 = self.br._find_composer(win)
                    try:
                        return bool(ta2) and not self._s(ta2, "AXValue").strip()
                    finally:
                        self._release(ta2)

                if not _wait(started, 6, 0.2):
                    raise ImageJobError("submit_unconfirmed")
            finally:
                self._release(win)
        finally:
            self._release(app)

    def _set_aspect(self, app: int, win: int, aspect: str) -> None:
        btn = _wait(lambda: self._button(win, ASPECT_DESCS), 4)
        if not btn:
            raise ImageJobError("aspect_button_not_found")
        try:
            item = None
            for attempt in range(2):
                item = self._menu_item(app, (aspect,))
                if item:
                    break
                self._press(btn)
                item = _wait(lambda: self._menu_item(app, (aspect,)), 3)
                if item:
                    break
            if not item:
                raise ImageJobError("aspect_not_available", aspect)
            try:
                self._press(item)
            finally:
                self._release(item)
            time.sleep(0.5)
        finally:
            self._release(btn)

    def wait_cards(self, timeout: float) -> tuple[int, str]:
        """Wait for generation to end. Returns (number of image cards, reply text)."""
        app = self._app()
        try:
            win = self._main(app)
            try:
                is_card = lambda el, r: self._s(el, "AXIdentifier").startswith(CARD_PREFIX)
                deadline = time.monotonic() + timeout
                last, stable, idle_no_card = -1, 0, 0
                while time.monotonic() < deadline:
                    busy = self.br._has_stop_button(win)
                    n = self._count(win, is_card)
                    if not busy and n > 0:
                        stable = stable + 1 if n == last else 0
                        if stable >= 2:
                            return n, self.reply_text()
                    elif not busy and n == 0:
                        idle_no_card += 1
                        if idle_no_card >= 8:  # ~16 s idle with no image: Gemini answered in text
                            return 0, self.reply_text()
                    else:
                        idle_no_card = 0
                    last = n
                    time.sleep(2.0)
                raise ImageJobError("image_wait_timeout")
            finally:
                self._release(win)
        finally:
            self._release(app)

    def reply_text(self) -> str:
        try:
            res = self.br.poll_conversation(self.pid)
        except Exception:
            return ""
        lines = [ln for ln in (res.get("text") or "").splitlines()
                 if ln.strip() and ln.strip() not in REMOVE_TOOL_DESCS + ATTACHMENT_PREVIEW_DESCS]
        if self.prompt_head:
            for i in range(len(lines) - 1, -1, -1):  # keep only what follows the last copy of our prompt
                if lines[i].startswith(self.prompt_head):
                    lines = lines[i + 1:]
                    break
        return "\n".join(lines)[-2000:]

    def save_card(self, index: int, stem: str) -> Path:
        """Save image card ``index`` as ~/Downloads/<stem>.<ext>; returns the saved path."""
        target = DOWNLOADS / stem
        app = self._app()
        try:
            win = self._main(app)
            try:
                card = self._find(win, lambda el, r: self._s(el, "AXIdentifier") == f"{CARD_PREFIX}{index}")
                if not card:
                    raise ImageJobError("image_card_not_found", str(index))
                try:
                    item = None
                    for _ in range(2):
                        # The context menu runs a modal loop, so AXShowMenu often reports an error
                        # even though the menu opened; trust the menu item instead of the return code.
                        self.br.perform_action(card, "AXShowMenu")
                        item = _wait(lambda: self._menu_item(app, SAVE_IMAGE_PREFIXES, prefix=True), 3)
                        if item:
                            break
                    if not item:
                        raise ImageJobError("save_menu_not_found")
                    try:
                        self._press(item)
                    finally:
                        self._release(item)
                finally:
                    self._release(card)
            finally:
                self._release(win)
            panel = _wait(lambda: self._window(app, "save-panel"), 10)
            if not panel:
                raise ImageJobError("save_panel_not_opened")
            try:
                self._save_location_downloads(app, panel)
                field = self._find(panel, lambda el, r: self._s(el, "AXIdentifier") == "saveAsNameTextField")
                if not field:
                    raise ImageJobError("save_name_field_not_found")
                try:
                    suffix = Path(self._s(field, "AXValue")).suffix.lower()
                    name = stem + (suffix if suffix in (".jpeg", ".jpg", ".png", ".webp", ".gif") else ".jpeg")
                    target = DOWNLOADS / name
                    cf_name = self.br._cfstr(name)
                    try:
                        self.br.ax.AXUIElementSetAttributeValue(field, self.br._attr("AXValue"), cf_name)
                    finally:
                        self.br.cf.CFRelease(cf_name)
                    if self._s(field, "AXValue") != name:
                        raise ImageJobError("save_name_set_failed")
                finally:
                    self._release(field)
                ok = self._find(panel, lambda el, r: self._s(el, "AXIdentifier") == "OKButton")
                if not ok:
                    raise ImageJobError("save_button_not_found")
                try:
                    self._press(ok)
                finally:
                    self._release(ok)
            finally:
                self._release(panel)

            def landed() -> bool:
                try:
                    s1 = target.stat().st_size
                    time.sleep(0.4)
                    return s1 > 0 and target.stat().st_size == s1
                except OSError:
                    return False

            if not _wait(landed, 30, 0.5):
                raise ImageJobError("saved_file_not_found", target.name)
            return target
        except ImageJobError:
            self._cancel_panels(app)
            raise
        finally:
            self._release(app)

    def _save_location_downloads(self, app: int, panel: int) -> None:
        where = self._find(panel, lambda el, r: self._s(el, "AXIdentifier") == "where popup")
        if not where:
            raise ImageJobError("save_location_popup_not_found")
        try:
            if self._s(where, "AXValue") in DOWNLOADS_LABELS:
                return
            side = self._outline(panel, *SIDEBAR_DESCS)
            if side:
                try:
                    any(self._select_row(side, label) for label in DOWNLOADS_LABELS)
                finally:
                    self._release(side)
                if _wait(lambda: self._s(where, "AXValue") in DOWNLOADS_LABELS, 3):
                    return
            self._press(where)
            item = _wait(lambda: self._find(where, lambda el, r: r == "AXMenuItem" and
                                            self._s(el, "AXTitle") in DOWNLOADS_LABELS), 3)
            if item:
                try:
                    self._press(item)
                finally:
                    self._release(item)
            if not _wait(lambda: self._s(where, "AXValue") in DOWNLOADS_LABELS, 3):
                self.br.perform_action(where, "AXCancel")
                raise ImageJobError("save_location_not_downloads", self._s(where, "AXValue"))
        finally:
            self._release(where)

    def title(self) -> str:
        return self.br.get_window_title(self.pid) or ""


def run_job(br: Any, pid: int, *, prompt: str, staged_refs: list[Path], aspect: str | None,
            wait_s: float, name_prefix: str, log: Callable[[str], None] | None = None) -> dict[str, Any]:
    """Run one image job. Saved files land in ~/Downloads as ``<name_prefix>-<i>.<ext>``."""
    drv = ChatImageDriver(br, pid, log)
    t0 = time.monotonic()
    drv.start()
    for ref in staged_refs:
        drv.attach(ref)
    drv.submit(prompt, aspect)
    n, reply = drv.wait_cards(wait_s)
    title = drv.title()
    if n == 0:
        raise ImageJobError("no_image_generated", reply)
    saved = [str(drv.save_card(i, f"{name_prefix}-{i + 1}")) for i in range(n)]
    return {"saved": saved, "chatTitle": title, "reply": reply, "seconds": round(time.monotonic() - t0, 1)}
