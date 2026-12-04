// Pilot mode helpers shared by the user management and the navigation.
import type { AdminUser } from "./api";

// An open approval request: waiting, and not being deleted (same rule as the API's
// GET /admin/users/pending-count).
export function isWaiting(u: AdminUser): boolean {
  return u.approval_status === "pending" && !u.deletion_pending;
}

// The user management tells the navigation's counter about the number it has just
// loaded, so the badge does not lag behind an approval.
export const PENDING_EVENT = "skriptor:pending-approvals";

export function announcePending(count: number): void {
  window.dispatchEvent(new CustomEvent<number>(PENDING_EVENT, { detail: count }));
}
