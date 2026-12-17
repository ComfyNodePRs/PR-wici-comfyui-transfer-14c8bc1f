# Paired Windows workspaces

Use the package from `wici-box/system/bootstrap/applications/comfyui`.
The Box service authenticates lifecycle actions. Remove the legacy forced-command
key after migration. Drain pending transfers before changing the service.

Provision a private `~/wici-fusion/transfer/clients/<id>` for each pairing.
Use a random 32-character lowercase hexadecimal ID. Each folder contains
a unique 64-character lowercase hexadecimal `receiver.key` and a 32-character
lowercase hexadecimal public `instance` marker. Use mode 0700 for the directory
and 0600 for files. Never share a receiver key across Windows installations.
Restart the idle service after a change to the list of pairings.

Restrict each SSH key to local forwarding to 127.0.0.1:8189 on the Box.
Deny shell, command execution, remote forwarding and access to the private
worker on 18189. Both services listen only on loopback. Pin the SSH host key.
The private worker trusts local Box services. Do not expose it via a generic
gateway or allow untrusted local accounts.

## Provision the Windows pairing

Windows Infer includes the receiver and a private Node runtime. Leave the standalone installer for legacy deployments. Current deployments still need a provisioned Box and an authorized, per-device profile. In the signed-in account's `%USERPROFILE%\.ssh\wici-comfy\` provision the following files using the verified device scope from Infer.

| File | Purpose |
| --- | --- |
| `<scope>.json` | JSON with host (paired IPv4), caFingerprint, instance, port (editor, e.g. 8189), tunnelPort (e.g. 28189) |
| `<scope>.hosts` | Pinned known-hosts entry |
| `<scope>.tunnel` | Forward-only private key |
| `<scope>.receiver` | Private copy of the receiver key for this pairing |

Allow only the account access to its credentials. Assign distinct editor and tunnel ports for each Box. Drain old queues before upgrading and stop any separate forwarding tasks. On connection or Open, Infer checks the device profile, prepares a private runtime under `%LOCALAPPDATA%\WiCi Infer\ComfyTransfer\managed\<scope>` and ensures the per-user sign-in task. The receiver supervises its SSH tunnel. An occupied editor port causes the receiver to record its new port in the matching profile. The receiver reports status in `<scope>.status.json`.

The Windows library is shared across paired devices on this account. Migration reuses `storage.json` or the old receiver's last reported data path. The default for a new library is `%USERPROFILE%\WiCi\ComfyUI`. Close browser workflows and finish transfers before moving the entire library, including `.wici-workspace`. Click Open ComfyUI or Open ComfyUI folder and select the relocated library. An unrelated folder will be refused. The app uninstaller keeps the data and pairing files. Revoke the device keys on the Box when retiring an account.

## Transfer and recovery

- Use Open ComfyUI in Connected Apps. Verify Ctrl+S and Save As under `workflows`. Keep the automatic backups in `workflows\.history`. Refresh an existing tab after changing devices.
- Native single image uploads through the proxy are limited to a 64 MiB multipart request. WiCi Load Image supports resumable uploads up to 512 MiB. Both use the exact original name plus size and chunk hashes. The local copy lives under `input/<id>`. A prompt restores referenced managed images from this directory before submission. Older filename-only references need one import to acquire an identity.
- The Box assigns a fresh prompt ID and binds it to the authenticated workspace. Untagged bridge tasks and unsigned vendor requests do not enter the delivery queue. The signed-in receiver verifies SHA-256 before acknowledging each original in `output/images`, `output/videos` or `output/audio`. Wait for Connected after a retry. Closing Infer or the browser does not end the receiver.
- The idle collector can expire unchanged files under the private `wici-client/<owner>` output prefix 24 hours after acknowledgement. Other node output paths stay intact. Only locally retained managed inputs are eligible for cleanup after seven days of inactivity. Partial uploads expire after 24 hours. Pending results are never expired by this policy. Monitor disk space. Pending metadata survives a restart once indexed. Clearing ComfyUI history before indexing can lose a delivery.
- To roll back, wait for pending receipts, stop and unregister only `WiCi-ComfyUI-AutoSave-<scope>`, then restore the previous idle user service and its original transfer state. Preserve local data, pairing material and outstanding Box files. Never enable all-output delivery on a shared instance.
