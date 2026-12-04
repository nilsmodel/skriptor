// A notice for the login page that has to survive a detour through the
// identity provider's logout: its post-logout redirect returns to the bare app
// URL, so a ?notice=… parameter would be lost. Kept per tab, shown once.
const KEY = "skriptor.login_notice";

export function rememberLoginNotice(notice: string): void {
  try {
    sessionStorage.setItem(KEY, notice);
  } catch {
    // Storage blocked: the login page just shows no notice.
  }
}

export function storedLoginNotice(): string | null {
  try {
    return sessionStorage.getItem(KEY);
  } catch {
    return null;
  }
}

export function clearLoginNotice(): void {
  try {
    sessionStorage.removeItem(KEY);
  } catch {
    // nothing to clear
  }
}
