import { beforeEach, describe, expect, it } from "vitest";
import { render, screen } from "@testing-library/react";
import type { Me, PrivacyPolicy, RetentionPolicy } from "../api";
import { I18nProvider } from "../i18n";
import { POLICY } from "../test/retentionFixtures";
import { RetentionCard } from "./RetentionCard";

const USER: Me = {
  id: "u1",
  email: "person@example.com",
  display_name: null,
  role: "user",
  auth_method: "local",
  must_change_password: false,
  totp_enabled: false,
  inactive_deletion_after: null,
};

function policy(over: Partial<RetentionPolicy> = {}, active = true): PrivacyPolicy {
  return { retention: { ...POLICY, ...over, active, mode: active ? "on" : "dry_run" }, notifications_enabled: false };
}

function renderCard(p: PrivacyPolicy | null, me: Me | null = USER, title?: string) {
  return render(
    <I18nProvider>
      <RetentionCard me={me} policy={p} title={title} />
    </I18nProvider>,
  );
}

// The value next to a label in the card's key/value list.
const value = (label: string) => screen.getByText(label, { selector: ".k" }).nextElementSibling!.textContent;

beforeEach(() => {
  localStorage.setItem("skriptor.locale", "en");
});

describe("Retention card", () => {
  it("renders nothing until the policy is known", () => {
    const { container } = renderCard(null);
    expect(container).toBeEmptyDOMElement();
  });

  it("says that nothing is deleted by period while retention is not active", () => {
    renderCard(policy({}, false));
    expect(screen.getByRole("heading", { name: "Retention of your data" })).toBeInTheDocument();
    expect(screen.getByText(/currently not deleted automatically by period\. You can delete your transcriptions/)).toBeInTheDocument();
    expect(document.querySelector(".kv")).toBeNull();
  });

  it("uses the public wording and a given title without an account", () => {
    renderCard(policy({}, false), null, "Currently set");
    expect(screen.getByRole("heading", { name: "Currently set" })).toBeInTheDocument();
    expect(screen.getByText(/You can delete your own transcriptions at any time/)).toBeInTheDocument();
  });

  it("lists the periods with singular and plural days", () => {
    renderCard(policy({ transcript_days: 1, job_days: 30, failed_job_days: 7, audit_days: 90, audit_network_days: 30 }));
    expect(value("Transcripts")).toBe("1 day after the job ended");
    expect(value("Entries of completed jobs")).toBe("30 days after the job ended");
    expect(value("Failed/cancelled jobs")).toBe("7 days after the job ended");
    expect(value("Security log")).toBe("90 days · IP addresses: 30 days");
    expect(screen.getByText(/You can delete transcriptions yourself earlier at any time\.$/)).toBeInTheDocument();
  });

  it("calls periods of 0 days unlimited", () => {
    renderCard(
      policy({
        media_delete_on_completion: false,
        media_max_days: 0,
        transcript_days: 0,
        job_days: 0,
        failed_job_days: 0,
        audit_days: 0,
        audit_network_days: 0,
        inactive_account_days: 0,
      }),
    );
    expect(value("Source recordings")).toBe("unlimited");
    expect(value("Transcripts")).toBe("unlimited");
    expect(value("Entries of completed jobs")).toBe("unlimited");
    expect(value("Failed/cancelled jobs")).toBe("unlimited");
    // No IP address period without one.
    expect(value("Security log")).toBe("unlimited");
    expect(value("Account")).toBe("not deleted for inactivity");
  });

  it("describes when the source recordings go", () => {
    const { unmount } = renderCard(policy({ media_delete_on_completion: true, media_max_days: 0 }));
    expect(value("Source recordings")).toBe("shortly after the job ended");
    unmount();

    renderCard(policy({ media_delete_on_completion: false, media_max_days: 3 }));
    expect(value("Source recordings")).toBe("3 days after the job was created; if it runs longer, when it ends");
  });

  it("explains the deletion of inactive accounts for each kind of reader", () => {
    const inactive = policy({ inactive_account_days: 365 });
    const { unmount } = renderCard(inactive, { ...USER, inactive_deletion_after: "2027-06-01T08:00:00Z" });
    const date = new Date("2027-06-01T08:00:00Z").toLocaleDateString();
    expect(value("Account")).toBe(`deleted from ${date} unless you sign in before then`);
    unmount();

    const admin = renderCard(inactive, { ...USER, role: "admin" });
    expect(value("Account")).toBe("Admin accounts are not deleted for inactivity");
    admin.unmount();

    const user = renderCard(inactive);
    expect(value("Account")).toBe("deleted after 365 days without a sign-in");
    user.unmount();

    // The public page: the period, and the public hint.
    renderCard(inactive, null);
    expect(value("Account")).toBe("deleted after 365 days without a sign-in");
    expect(screen.getByText(/described in the operator's privacy notice/)).toBeInTheDocument();
  });
});
