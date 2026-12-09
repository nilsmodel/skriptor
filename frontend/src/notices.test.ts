import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearLoginNotice, rememberLoginNotice, storedLoginNotice } from "./notices";

const KEY = "skriptor.login_notice";

beforeEach(() => sessionStorage.clear());
afterEach(() => vi.restoreAllMocks());

describe("login notice kept across the identity provider's logout", () => {
  it("is remembered per tab, read back and cleared", () => {
    expect(storedLoginNotice()).toBeNull();
    rememberLoginNotice("account_deleted");
    expect(sessionStorage.getItem(KEY)).toBe("account_deleted");
    expect(storedLoginNotice()).toBe("account_deleted");
    clearLoginNotice();
    expect(sessionStorage.getItem(KEY)).toBeNull();
    expect(storedLoginNotice()).toBeNull();
  });

  it("does not fail when the browser blocks the storage", () => {
    const blocked = () => {
      throw new DOMException("blocked", "SecurityError");
    };
    const set = vi.spyOn(Storage.prototype, "setItem").mockImplementation(blocked);
    const get = vi.spyOn(Storage.prototype, "getItem").mockImplementation(blocked);
    const remove = vi.spyOn(Storage.prototype, "removeItem").mockImplementation(blocked);

    expect(() => rememberLoginNotice("account_deleted")).not.toThrow();
    expect(storedLoginNotice()).toBeNull();
    expect(() => clearLoginNotice()).not.toThrow();
    expect(set).toHaveBeenCalledWith(KEY, "account_deleted");
    expect(get).toHaveBeenCalledWith(KEY);
    expect(remove).toHaveBeenCalledWith(KEY);
  });
});
