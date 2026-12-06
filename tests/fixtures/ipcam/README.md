# IPCam 2.1.0 Sanitized Firmware Fixtures (Phase H0a / H0b)

Committed fixtures in this directory capture real camera `CapabilitySet` and `IPCam` node replies (including P2PK `-70` unsupported-node replies) keyed by `<model>__<firmware_version>.json`.

## Rules
1. **Generate strictly via the standalone read-only probe:**
   ```bash
   NVR_PASS="<device_password>" python -m spike.ipcam_probe \
     --device-id "<esee_id>" --user admin --out-dir tests/fixtures/ipcam
   ```
2. **Allowlist-only sanitization:** All MAC addresses, IP addresses, Device IDs, serial numbers, SSIDs, ICCIDs, IMEIs, and credentials are replaced with typed `<REDACTED_*>` placeholders; unknown leaf strings fail closed to `<REDACTED_NON_ALLOWLISTED>`.
3. **Manual diff review:** Always inspect `git diff tests/fixtures/ipcam/` by hand before committing a new capture.
4. **Automated CI gate:** `tests/unit/test_ipcam_fixture_hygiene.py` scans every `*.json` file in this directory on every test run and fails on any unredacted PII pattern (while allowlisting firmware version keys such as `FWVersion`).
