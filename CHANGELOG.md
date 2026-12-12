# Changelog

## 2.3.2

- New image jobs, pair creation and task dispatch wait while Gemini is frontmost. The bridge no longer uses File → Open App to reopen a closed main window.
- Image menus are selected directly from the trigger's hosting view when available. Open and save panels move to the corner without the usual slide animation. Menus and panels can still flash briefly.
- A file panel can unhide Gemini. The bridge restores its hidden state after the panel closes if the user has not taken the foreground. During image generation the bridge waits for the user to leave Gemini and checks the conversation before resuming.

## 2.3.1

Fixes from the first production day of image generation.

- **No more false "no image generated".** Gemini often finishes the text of a reply well before the image card shows up. The bridge gave up after 16 idle seconds and reported `no_image_generated` while the image was still on its way. It now waits until Gemini has written a reply that stays unchanged for 60 seconds, and keeps waiting while nothing has been written. Failures now name the Gemini chat so the image can be found by hand.
- **Focused image cards are recognized.** A card's identifier gains suffixes (`…_card_0-tab_stop_rich_image_primary_edit-…`) once it has focus; cards are now matched by index.
- **One file panel per job.** All reference images are selected in a single open panel instead of one panel per image, and the open and save panels are pushed into the bottom-left screen corner as soon as they appear. macOS keeps a thin sliver on screen; the position is not remembered for panels you open yourself.
- **Reference order is kept and checked.** The panel hands over a multi-selection newest-first, so references are staged last-to-first; the composer's attachment names are then compared with the requested order, falling back to one panel per file if they differ.
- **Nothing foreign gets sent.** Starting a "new chat" on an empty chat kept a leftover draft attachment. Leftovers are now cleared before each job, and the job refuses to send unless the composer holds exactly its own references, in order.

## 2.3.0

- **Image generation in chat mode.** New MCP tools `gemini_image_generate` / `gemini_image_wait` and CLI `image generate` / `image request` use Gemini's chat-mode "Create image" tool (Nano Banana). Reference images (up to 6) can be attached for edits and character consistency; aspect ratios 1:1, 9:16, 3:4, 4:3 and 16:9 are supported. The original files, including their C2PA Content Credentials, are saved into the folder you name. Everything runs through Accessibility in the background: Gemini is never activated and the clipboard is not used. Image jobs share the one Gemini window with tasks and only start while no task is running.
- **Replies that carry an image no longer hang the queue.** When a Task reply contained an image, its text (including the DONE marker) sat inside the image card and was not read, so the task stayed in flight until it timed out. Image-card text is now read.
- Checked against Gemini.app 1.153.4.

## 2.2.2

Fixes from a long multi-pair session where Gemini.app froze twice and most tasks failed.

- **Gemini no longer freezes when several pairs are busy.** macOS hang reports showed Gemini 1.147's window stuck in a loop when the bridge switched chats and typed while another chat was still generating. Tasks now run one at a time across all pairs (`max_parallel_tasks`, default 1). Tasks also wait while a paired chat still shows "In progress". After switching chats the bridge waits for the window to settle, and it sets the prompt text once. `gemini_pair_init` stays pending while a task is running and creates the chat once Gemini is idle.
- **A frozen Gemini is reported.** `gemini_health`, `doctor` and `gemini_wait` say `gemini_not_responding` with the fix (force quit and reopen Gemini) instead of looking healthy, and dispatch pauses until Gemini answers again.
- **Stopped answers are no longer delivered as replies.** A chat that only shows "You stopped this response" fails with `gemini_response_stopped`. Partial answers are delivered with `captureChannel: ax_capture_stopped`. UI labels such as `info` are stripped.
- **Per-task time limit.** `gemini_send` takes `max_task_minutes` (CLI `--max-task-minutes`). On timeout the result includes `partialMessage` with what Gemini had written.
- Checked against Gemini.app 1.150.3.

## 2.2.1

- One-command install: `scripts/install.sh --install-service --add-to-path` installs the background service, adds `~/.local/bin` to `~/.zshrc` once (with a backup), and opens System Settings → Accessibility with `Python.app` selected in Finder when permission is missing (`--no-open` skips this).
- `SKILL.md` setup steps are written for an AI agent to run end to end, including MCP registration for every Claude config directory, Codex, and Antigravity.
- No runtime changes. Existing 2.2.0 installs keep working; re-run `install.sh` only if you want the new installer.

## 2.2.0

- Agents can create and pair Gemini Task conversations through the background service.
- Renamed the project to `gemini-task-bridge`. Existing commands, runtime paths, environment variables, and LaunchAgents remain compatible. No data is moved.
- CLI and MCP errors explain what went wrong and what to do next. `doctor` reports readiness in stages.

Upgrading from an older release? Rerun `scripts/install.sh`, then follow the controlled cutover in [SKILL.md](skills/gemini-task-bridge/SKILL.md) before enabling the new features.
