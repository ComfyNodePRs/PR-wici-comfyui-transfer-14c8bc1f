# Paired Windows editor on a shared ComfyUI service

The supported configuration has one Windows account per ComfyUI instance. Internal Lovart and Figma bridges can submit to the same loopback server. They do not use the editor receiver. Job selection protects delivery routing. ComfyUI's normal history and file APIs are still shared, so use a separate instance for each mutually untrusted user.

## First use from Windows Infer

For a new Box image, stage the control helper under the service account with
`bash deploy/stage-control.sh /path/to/wici-environment-bootstrap/runtime/voice-lab`.
Use the tested scheduler adapter with Python 3.12, venv, NVIDIA drivers,
WiCi Scheduler and a persistent systemd user manager. The script refuses
to overwrite existing runtime files. Provision the private transfer key and
instance file as in step 2 below. Use the normal tunnel key.

For new control keys use this authorized_keys forced command with the actual
absolute service home and the paired public key.

```text
restrict,command="/usr/bin/python3.12 -I /home/wici/wici-fusion/runtime/comfy-control/deploy/comfy_control.py" ssh-ed25519 <paired-public-key>
```

Set `"comfyControl": 1` in the matching Windows scope JSON only after provisioning
the restricted command. Legacy start-only keys must omit this field, since their
forced command would start the service even for a status query. Device setup
owns credential provisioning and rotation. Do not enable shell access.

The helper accepts the existing start command and exact status/install requests
for the paired instance and tested version. SSH exit codes are 40 installed,
41 absent, 42 installing, 43 failed and retryable, and 44 unverified. An
occupied port or conflicting service blocks installation.

**Install ComfyUI on Box** starts one transient user unit. It downloads the
reviewed 0.49.0 archive and verifies its SHA-256 before extraction. An isolated
environment uses matching upstream frontend and Python requirements. For offline
installation stage the archive at `~/wici-fusion/packages/comfyui-0.49.0.tar.gz`
and a complete trusted Python 3.12 CUDA wheelhouse in `~/wici-fusion/packages/wheels/`.
Populate `~/wici-fusion/models/<category>/` with existing weights or symlinks
before installation. The installer downloads no models. Optionally stage the
reviewed Samsung nodes as `~/wici-fusion/packages/samsung_ad_nodes.py`.

Closing Infer leaves the installation running. Recheck after reconnecting.
Inspect failures with `journalctl --user -u wici-comfy-install.service`.
After installation use **Open ComfyUI** to start the service and open the
verified editor. Update the recommended version, commit and digest together
with Infer only after hardware acceptance.

## Prepare the Box with an existing installation

1. Use an installed ComfyUI with a private workspace and the Scheduler launcher from `wici-environment-bootstrap/runtime/voice-lab/start-box-comfy.sh`. Stage its runtime helpers alongside it. The example [user unit](wici-comfy.service) expects `~/wici-fusion/app/main.py`, `app/.venv/bin/python`, `runtime/voice-lab`, `workspace/{input,output,temp,user}` and `transfer` under the same root. Keep installed model paths reachable from the app. No weights are bundled.
2. Install this repository's root Python files and web directory in `app/custom_nodes/ComfyUI-WiCi-Transfer`. Use an empty private transfer state directory for each pairing. Supply a random 32-byte key encoded as 64 lowercase hexadecimal characters in `transfer/receiver.key`. Write `WICI_TRANSFER_INSTANCE=<32 lowercase hex digits>` to `transfer/instance.env` with an independent stable random identifier. Keep keys and state out of Git. Use permissions 0700 on the state directory and 0600 on private files.
3. Drain old queues and verify Scheduler has no active owner request before changing the unit. Keep an offline copy of the old configuration. Use the example as the user's `wici-comfy.service` with `WICI_SCOPED_DELIVERY=1`, local workflow support and loopback-only port 8189. Leave the system Box stack on its own service launcher. Do not expose the raw ComfyUI listener to the LAN.
4. Configure the existing image and video bridges for managed mode on this same loopback URL. The gateway must use the same workspace and the generation inventory from wici-box. Verify the instance marker and that pending downloads reject unauthenticated requests. Keep the authenticated control service independent of the editor.
5. Restrict the Windows start key to `systemctl --user start --no-block wici-comfy.service` and the separate forwarding key to the workspace port. Pin the Box host key before use.

## Provision the Windows pairing

Windows Infer includes the receiver and a private Node runtime. Leave the standalone installer for legacy deployments. Current deployments still need a provisioned Box and an authorized, per-device profile. In the signed-in account's `%USERPROFILE%\.ssh\wici-comfy\` provision the following files using the verified device scope from Infer.

| File | Purpose |
| --- | --- |
| `<scope>.json` | JSON with host (paired IPv4), caFingerprint, instance, port (editor, e.g. 8189), tunnelPort (e.g. 28189) |
| `<scope>` | Restricted service private key |
| `<scope>.hosts` | Pinned known-hosts entry |
| `<scope>.tunnel` | Forward-only private key |
| `<scope>.receiver` | Private copy of the receiver key for this pairing |

Allow only the account access to its credentials. Assign distinct editor and tunnel ports for each Box. Drain old queues before upgrading and stop any separate forwarding tasks. On connection or Open, Infer checks the device profile, prepares a private runtime under `%LOCALAPPDATA%\WiCi Infer\ComfyTransfer\managed\<scope>` and ensures the per-user sign-in task. The receiver supervises its SSH tunnel. An occupied editor port causes the receiver to record its new port in the matching profile. The receiver reports status in `<scope>.status.json`.

The Windows library is shared across paired devices on this account. Migration reuses `storage.json` or the old receiver's last reported data path. The default for a new library is `%USERPROFILE%\WiCi\ComfyUI`. Close browser workflows and finish transfers before moving the entire library, including `.wici-workspace`. Click Open ComfyUI or Open ComfyUI folder and select the relocated library. An unrelated folder will be refused. The app uninstaller keeps the data and pairing files. Revoke the device keys on the Box when retiring an account.

## Transfer and recovery

- Use Open ComfyUI in Connected Apps. Verify Ctrl+S and Save As under `workflows`. Keep the automatic backups in `workflows\.history`. Refresh an existing tab after changing devices.
- Native single image uploads through the proxy are limited to a 64 MiB multipart request. WiCi Load Image supports resumable uploads up to 512 MiB. Both use the exact original name plus size and chunk hashes. The local copy lives under `input/<id>`. A prompt restores referenced managed images from this directory before submission. Older filename-only references need one import to acquire an identity.
- The verified proxy assigns an unpredictable prompt ID and signs it. The Box consumes the ticket before queueing. Untagged bridge tasks and unsigned vendor requests do not enter the delivery queue. The signed-in receiver verifies SHA-256 before acknowledging each original in `output/images`, `output/videos` or `output/audio`. Wait for Connected after a retry. Closing Infer or the browser does not end the receiver.
- The idle collector can expire unchanged files under the private `wici-client/<prompt_id>` output prefix 24 hours after acknowledgement. Other node output paths stay intact. Only locally retained managed inputs are eligible for cleanup after seven days of inactivity. Partial uploads expire after 24 hours. Pending results are never expired by this policy. Monitor disk space. Pending metadata survives a restart once indexed. Clearing ComfyUI history before indexing can lose a delivery.
- To roll back, wait for pending receipts, stop and unregister only `WiCi-ComfyUI-AutoSave-<scope>`, then restore the previous idle user service and its original transfer state. Preserve local data, pairing material and outstanding Box files. Never enable all-output delivery on a shared instance.

## Repeated installation and start requests

The forced command holds a short file lock across state inspection and
submission. Concurrent clients share one installer unit and one service unit.
An active or starting service returns success without a restart. Infer waits
for the instance marker before opening the browser. Use the Bootstrap launcher
with the shared Box state lock. The paired service suppresses automatic restarts
on duplicate-owner exit 75. Never remove a live lock file.
