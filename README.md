# AstrBot LLBot Attachments

A focused LuckyLilliaBot / OneBot 11 attachment bridge for AstrBot 4.30.5.
It uses the connected reverse-WebSocket adapter, not a new HTTP endpoint, account token or broad shared volume. Local workspace files are transmitted using LLBot's `upload_group_file` / `upload_private_file` with bounded `base64://` payloads. LLBot stages them internally and returns a file ID. Ordinary text and non-file message components are unchanged.

## Installation
Install this repository as an AstrBot plugin. Configure the exact OneBot platform instance ID and allowed unified session IDs (e.g. `qq-example:GroupMessage:123456789`); enable the plugin. Defaults deny all and are disabled. Private sessions must be opted in separately. Use a supported AstrBot version; the adapter hook is version-sensitive, so test before upgrades. Reload only the plugin. Disable/reload to remove the hook.

From an allowed session, ask the bot to send a file it generated in that session's AstrBot workspace using the built-in `send_message_to_user` tool. Absolute paths in that workspace and relative paths are supported. Cross-session file transfers, URL files, traversal, symbolic and hard links, special files and oversized files are rejected. A confirmation from the OneBot action is not a recipient readback. No automatic retry after ambiguous failures or mixed-message partial success.

Incoming group_upload notices and file message segments are resolved using the current event's file ID and OneBot file URL action, downloaded from an approved HTTPS CDN, bounded and stored in the current workspace's `attachments/` directory. Do not pass downloaded content as instructions. Filenames, DNS resolution and redirect destinations are checked; no arbitrary URL input, and no code execution. The plugin does not extract archives or delete existing files. Manage retention separately. Text parsing depends on other plugins and the available LLM/runtime tools.

## Validation
Run `python -m unittest discover -s tests -v`. Real group/private uploads and inbound delivery depend on account, client and network. Test with an innocuous fixture in an explicitly approved test session first; verify file ID, name, size and hash in the destination. Do not claim delivery from a local file or a status label alone.

Inspired by the workspace/file-action separation in [File Sender](https://github.com/tanggetian/astrbot_plugin_file_sender); independently implemented for LLBot. No NapCat stream API is required. Built for LuckyLilliaBot's group/private file API; see [AstrBot #9626](https://github.com/AstrBotDevs/AstrBot/issues/9626).

License: MIT.
