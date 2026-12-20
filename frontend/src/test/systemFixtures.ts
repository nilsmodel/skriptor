// Test data for the admin card "System" (GET /admin/system).
import type { SystemInfo, UpdateStatus } from "../api";

export const SHA = "0123456789abcdef0123456789abcdef01234567";

export function systemInfo(over: Partial<SystemInfo> = {}): SystemInfo {
  return {
    version: "0.3.0",
    revision: null,
    releases_url: "https://github.com/example-org/skriptor/releases",
    update_check: false,
    update: null,
    ...over,
  };
}

export function updateStatus(over: Partial<UpdateStatus> = {}): UpdateStatus {
  return {
    state: "current",
    latest: "v0.3.0",
    checked_at: "2026-12-20T09:30:00Z",
    release_url: "https://github.com/example-org/skriptor/releases/tag/v0.3.0",
    ...over,
  };
}
