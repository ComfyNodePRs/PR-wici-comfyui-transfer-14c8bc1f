# WiCi Transfer for ComfyUI

This development package connects one dedicated ComfyUI instance to one Windows user over an existing SSH tunnel. The browser uploads the selected image and the Windows receiver pulls finished outputs. The local library listens only on Windows loopback.

## Manage local workflows

Open **WiCi** in the editor sidebar. The library lists editable workflow JSON files in the Windows `workflows` directory alongside `transfer`. It skips API prompts, non-workflow files, nested directories, links and files larger than 16 MiB.

- Search by name and click a workflow to open it. Click **刷新** for files changed outside the editor.
- **保存到本机** saves the active canvas to Windows. The first save asks for a name. **另存为** creates another file. Save explicitly before closing. ComfyUI's own Save command and Ctrl+S retain their original behavior.
- **重命名** renames a file. **归档** removes it from the active list. Edits and archives preserve earlier contents under `workflows\.history`. Open an earlier version under **历史版本**, then save it under a different name to restore it. History is retained until the user removes it.
- Conflicting names and outdated revisions are rejected. Save your changes as a separate file before reopening an externally modified workflow.

Local save operations write the graph to Windows. Running a workflow still sends its execution data to ComfyUI. The JSON references images by identifier, so keep the original client files and any Box inputs used by a workflow.

## Live previews

Set `--preview-method latent2rgb --preview-size 128` on the Box. Use the default preview setting in the editor. The sidebar shows step progress and the latest frame over the existing WebSocket, coalescing rapid updates and ignoring duplicates. This requires no extra weights. Models without compatible preview support may show only progress.

After completion, the panel requests an in-memory WebP thumbnail of a saved output for that job. The longest side is at most 320 pixels. Inputs, temporary files, unsupported formats and images over 32 megapixels are skipped. Preview frames and thumbnails stay out of the automatic save queue. The receiver downloads original outputs independently.

## Load an image

1. Open the editor at `http://127.0.0.1:8189/` and add **WiCi → WiCi Load Image**. Reload an already open editor after installing the node.
2. Click **Choose image** or drop a file on the node. Wait for the preview, then connect IMAGE and optionally MASK as with Load Image. Use the dropdown to select a previously imported file.
3. If the connection drops, the browser retries. After a reload, choose the same file again to resume. Partial imports expire after 24 hours without activity and are removed on the next upload check.

The upload identity includes the **exact filename with extension**, byte count and ordered SHA-256 digests of 1 MiB chunks. Local directories are never sent. Within a dedicated instance, only exact name and content matches skip file transfer. A renamed copy, a case-only change, or a new revision under an old name creates a separate asset. Workflows retain the name and identifier, so the earlier version stays selectable. The original Windows file remains in place.

The node supports single-frame PNG, JPEG, WebP and BMP up to 512 MiB and 89 million pixels. The transfer state and ComfyUI input directory must be on the same filesystem for atomic publication. Verified images are stored under `input/wici/<id>/<original name>`. Completed inputs are retained until removed by the operator. Keep them while workflows reference them. The standard Load Image widget uses its own upload path.

Browser upload requests use the same-origin loopback editor. Anyone with access to this private editor can upload and select images. Do not expose the service on a shared network. The browser receives no Windows receiver credential.

## Use

- Add **WiCi → WiCi Save to Windows** in place of Save Image and connect an IMAGE input. The node uses ComfyUI's original image writer.
- On a private single-user Box, the operator can opt into `WICI_TRANSFER_ALL=1`. This includes ordinary Save Image nodes and other completed media outputs without editing workflows. **Every client of this ComfyUI instance shares that destination.** Do not enable this mode on a shared service.
- Preview and input files, failed jobs, and files outside the ComfyUI output directory are excluded. The list of media extensions is in `outbox.py`. PNG images were verified on real hardware. Other formats require testing with the corresponding nodes.
- Find completed files in the Windows `output` directory beside the `transfer` directory. Subfolders are flattened. Different files with a matching name use a transfer ID suffix. An existing file with the same name and SHA-256 is reused.
- Windows checks the queue every three seconds while connected. Closing the browser or Infer does not stop the receiver. The user must be signed in for the receiver to run.

## Private deployment

1. Use Python 3.11+ and a ComfyUI server bound to loopback. Copy all root Python files and the entire `web` folder into `custom_nodes/ComfyUI-WiCi-Transfer`. On an instance using `--disable-all-custom-nodes`, add `--whitelist-custom-nodes ComfyUI-WiCi-Transfer`. Keep other launch options in place. The extension uses ComfyUI's existing aiohttp and Pillow installations.
2. Set `WICI_TRANSFER_STATE` to a private directory outside ComfyUI's web, input, output, and user directories. Put a unique cryptographically random 32-byte secret encoded as 64 lowercase hexadecimal characters in `receiver.key` there. Deliver the same file over an authenticated private connection to `%LOCALAPPDATA%\WiCi Infer\ComfyTransfer\receiver.key` in the Windows account. Keep both copies private and outside source control. Use a different secret for every pairing.
3. After the queue drains, restart only ComfyUI. Check that the node appears and requests without a key to `/wici/transfer/pending` return HTTP 401. Forward Windows `127.0.0.1:8189` to this one instance through a pinned, trusted SSH connection. The receiver assumes this endpoint belongs to the dedicated Box. Stop the receiver before repointing the tunnel.
4. Install Node.js 22+ and copy the files under `windows` into a private directory such as `D:\WiCi\ComfyUI\transfer` on NTFS. Use Windows PowerShell 5.1 as the signed-in user to run `.\install.ps1` from that directory. The installer adds and starts the limited, per-user task `WiCi-ComfyUI-AutoSave`. Its sibling `output` directory stores completed files.
5. For the local library set `WICI_LOCAL_WORKFLOWS=1` on the Box and restart ComfyUI while idle. Reload the editor at `http://127.0.0.1:8189/`. The Windows task binds the library to `127.0.0.1:18189` only. To upgrade an existing installation, stop the task, replace the files in `transfer` and restart the task.
6. Run a workflow. Verify the finished file on Windows before removing any original. The receiver does not delete Box files. A Windows acknowledgment removes only the delivery record.

Use a trusted single-user editor. The local library requires the editor origin and a pairing proof. Both services compute separate HMACs over a random challenge without exposing the receiver key to the browser. Scripts inside the paired editor can access the library. Enabling the integration adds the specific Windows workflow URL to the editor page's default connection policy when external API nodes are disabled.

## Delivery and recovery

For Infer's optional device check, set `WICI_TRANSFER_INSTANCE` to a different, stable 32-character lowercase hexadecimal identifier per server. Store the same identifier in the local profile for the paired Box. The read-only `GET /wici/transfer/instance` endpoint returns that public value. Use an independent random identifier, never the receiver key. A pinned SSH connection remains required.

- The server checks ComfyUI's completed history every two seconds. Indexed transfers survive a receiver outage and a server restart through SQLite. A job removed from history before indexing may be missed. Keep the output file in place until receipt. Each pending record references the original file. Moving or overwriting that file can prevent recovery.
- The receiver downloads to a private staging filename in the destination directory. After interruption it requests the remaining byte range. It checks length and SHA-256, publishes the completed file with an NTFS hard link, removes the staging name and then acknowledges. Be aware that full disk, unsupported filenames, and permission failures leave deliveries pending. Output files on the server and pending records currently require operator-managed retention.
- Stop or restart the task using `Stop-ScheduledTask` or `Start-ScheduledTask` with `-TaskName WiCi-ComfyUI-AutoSave`. To inspect errors, stop the task, wait for the receiver to exit, and run `node .\receiver.cjs` in the transfer directory. Credentials are read from the user profile.
- To remove, stop and unregister this task only. Disable the extension and remove its environment settings and whitelist entry after all transfers finish. Restart ComfyUI when idle. Preserve user outputs and workflows. The separate SSH tunnel and Infer installation are unchanged.
- With Pillow and aiohttp installed, run `python -B -m unittest discover -s tests` and `node --test --test-concurrency=1 tests/receiver.test.cjs tests/workflows.test.cjs tests/upload.test.mjs tests/preview.test.mjs` from the package root.
