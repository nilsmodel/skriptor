import { useEffect, useRef, useState } from "react";
import { api, errorMessage, type AdminUser, type DeletionPending, type Message } from "../api";
import { announcePending, isWaiting } from "../approval";
import { useAuth } from "../auth";
import LegalLinksSettings from "../components/LegalLinksSettings";
import PilotSettings from "../components/PilotSettings";
import RetentionSettings from "../components/RetentionSettings";
import SystemCard from "../components/SystemCard";
import { formatDate } from "../format";
import { useI18n } from "../i18n";
import { startDownload } from "../navigation";

type Filter = "all" | "pending";

// The admins' mail about a new request links to /admin?approval=pending.
function initialFilter(): Filter {
  return new URLSearchParams(window.location.search).get("approval") === "pending" ? "pending" : "all";
}

export default function Admin() {
  const { me, config } = useAuth();
  const { t, tn, lang } = useI18n();
  const [users, setUsers] = useState<AdminUser[]>([]);
  const [filter, setFilter] = useState<Filter>(initialFilter);
  const [error, setError] = useState<Message | null>(null);
  const [info, setInfo] = useState<string | null>(null);
  // Approve, reject and delete remove the button that was used (or its row), so
  // focus goes to the heading as soon as one of them starts. The result follows
  // as a status message or alert: moved after it, focus would cut it off.
  const headRef = useRef<HTMLHeadingElement>(null);

  async function load() {
    try {
      const list = await api.adminUsers();
      setUsers(list);
      announcePending(list.filter(isWaiting).length);
    } catch (e) {
      setError(errorMessage(e, t("admin.load_error")));
    }
  }

  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  async function act(fn: () => Promise<unknown>) {
    setError(null);
    setInfo(null);
    try {
      await fn();
      await load();
    } catch (e) {
      setError(errorMessage(e, t("account.err_generic")));
    }
  }

  const waiting = users.filter(isWaiting);
  const shown = filter === "pending" ? waiting : users;
  // Waiting or rejected, and not being deleted (the API refuses those with 409).
  const approvable = (u: AdminUser) =>
    !u.deletion_pending && (u.approval_status === "pending" || u.approval_status === "rejected");

  function confirmDelete(u: AdminUser): boolean {
    let text = t("admin.delete_confirm", { email: u.email });
    if (u.identity_provider === "keycloak") text += "\n\n" + t("admin.delete_confirm_sso");
    return confirm(text);
  }

  async function remove(u: AdminUser) {
    if (!confirmDelete(u)) return;
    headRef.current?.focus();
    setError(null);
    setInfo(null);
    try {
      const pending: DeletionPending | undefined = await api.adminDeleteUser(u.id);
      if (pending) {
        const key = pending.reason === "active_jobs" ? "admin.delete_pending_jobs" : "admin.delete_pending_retry";
        setInfo(t(key, { email: u.email }));
      }
      await load();
    } catch (e) {
      setError(errorMessage(e, t("account.err_generic")));
    }
  }

  // Pilot mode: let a waiting account in, or turn it away (= disable it).
  async function approve(u: AdminUser) {
    headRef.current?.focus();
    await act(async () => {
      await api.adminApproveUser(u.id);
      setInfo(t("admin.approved_msg", { email: u.email }));
    });
  }

  async function reject(u: AdminUser) {
    if (!confirm(t("admin.reject_confirm", { email: u.email }))) return;
    headRef.current?.focus();
    await act(async () => {
      await api.adminRejectUser(u.id);
      setInfo(t("admin.rejected_msg", { email: u.email }));
    });
  }

  // Data export of an account (access requests that reach the operator; also for
  // disabled accounts, which cannot sign in to export themselves).
  async function exportUser(u: AdminUser) {
    setError(null);
    setInfo(null);
    try {
      const { url } = await api.adminExportUser(u.id);
      startDownload(url);
      setInfo(t("admin.export_started", { email: u.email }));
    } catch (e) {
      setError(errorMessage(e, t("account.err_generic")));
    }
  }

  return (
    <>
      <div className="card">
        <div className="between admin-head">
          <h2 ref={headRef} tabIndex={-1}>
            {t("admin.title")}
            {waiting.length > 0 && (
              <span className="badge running title-count">
                {tn("admin.pending_count", waiting.length)}
              </span>
            )}
          </h2>
          {(waiting.length > 0 || filter === "pending") && (
            <div className="seg approval-filter" role="group" aria-label={t("admin.filter_label")}>
              <button
                type="button"
                className={filter === "all" ? "on" : ""}
                aria-pressed={filter === "all"}
                onClick={() => setFilter("all")}
              >
                {t("admin.filter_all", { n: users.length })}
              </button>
              <button
                type="button"
                className={filter === "pending" ? "on" : ""}
                aria-pressed={filter === "pending"}
                onClick={() => setFilter("pending")}
              >
                {t("admin.filter_pending", { n: waiting.length })}
              </button>
            </div>
          )}
        </div>
        {error && (
          <div className="alert error" role="alert" lang={error.lang}>
            {error.text}
          </div>
        )}
        {/* Always present, so that a new message is announced reliably. */}
        <div role="status">{info && <div className="alert info">{info}</div>}</div>
        {shown.length === 0 && filter === "pending" ? (
          <p className="muted">{t("admin.pending_none")}</p>
        ) : (
          <div className="table-wrap">
            <table className="table-cards">
              <thead>
                <tr>
                  <th>{t("admin.col_email")}</th>
                  <th>{t("admin.col_source")}</th>
                  <th>{t("admin.col_role")}</th>
                  <th>{t("admin.col_2fa")}</th>
                  <th>{t("admin.col_status")}</th>
                  <th>{t("admin.col_actions")}</th>
                </tr>
              </thead>
              <tbody>
                {shown.map((u) => (
                  <tr key={u.id}>
                    <td data-label={t("admin.col_email")}>
                      {u.email}
                      {u.id === me?.id && <span className="small muted"> {t("admin.you")}</span>}
                    </td>
                    <td data-label={t("admin.col_source")} className="small muted">
                      {u.identity_provider === "keycloak" ? t("admin.source_sso") : t("admin.source_local")}
                    </td>
                    <td data-label={t("admin.col_role")}>
                      {u.role === "admin" ? (
                        <span className="badge role-admin">{t("admin.role_admin")}</span>
                      ) : (
                        t("admin.role_user")
                      )}
                    </td>
                    <td data-label={t("admin.col_2fa")}>{u.totp_enabled ? "✓" : "—"}</td>
                    <td data-label={t("admin.col_status")}>
                      {u.deletion_pending ? (
                        <span className="cell-lines">
                          <span className="badge canceled" title={t("admin.deletion_pending_hint")}>
                            {t("admin.deletion_pending")}
                          </span>
                          <span className="deletion-note touch-hint">{t("admin.deletion_pending_hint")}</span>
                        </span>
                      ) : u.approval_status === "pending" ? (
                        <span className="cell-lines">
                          <span className="badge running" title={t("admin.approval_pending_hint")}>
                            {t("admin.approval_pending")}
                          </span>
                          <span className="deletion-note touch-hint">{t("admin.approval_pending_hint")}</span>
                        </span>
                      ) : u.approval_status === "rejected" ? (
                        <span className="cell-lines">
                          <span className="badge failed" title={t("admin.rejected_hint")}>
                            {t("admin.rejected")}
                          </span>
                          <span className="deletion-note touch-hint">{t("admin.rejected_hint")}</span>
                        </span>
                      ) : u.disabled ? (
                        <span className="badge failed">{t("admin.disabled")}</span>
                      ) : (
                        <span className="cell-lines">
                          <span>{t("admin.active")}</span>
                          {u.inactive_deletion_at && (
                            <>
                              <span className="deletion-note" title={t("admin.inactive_deletion_hint")}>
                                {t("admin.inactive_deletion", { date: formatDate(u.inactive_deletion_at, lang) })}
                              </span>
                              <span className="deletion-note touch-hint">{t("admin.inactive_deletion_hint")}</span>
                            </>
                          )}
                        </span>
                      )}
                    </td>
                    <td data-label={t("admin.col_actions")}>
                      <div className="tag-list">
                        {approvable(u) && (
                          <button className="small" onClick={() => approve(u)}>
                            {t("admin.approve")}
                          </button>
                        )}
                        {!u.deletion_pending && u.approval_status === "pending" && (
                          <button className="secondary small" onClick={() => reject(u)}>
                            {t("admin.reject")}
                          </button>
                        )}
                        {u.deletion_pending ? null : u.identity_provider === "keycloak" ? (
                          <span className="small muted">{t("admin.role_via_sso")}</span>
                        ) : (
                          <button
                            className="secondary small"
                            onClick={() =>
                              act(() => api.adminUpdateUser(u.id, { role: u.role === "admin" ? "user" : "admin" }))
                            }
                          >
                            {u.role === "admin" ? t("admin.to_user") : t("admin.to_admin")}
                          </button>
                        )}
                        {!u.deletion_pending && (u.approval_status ?? "approved") === "approved" && (
                          <button
                            className="secondary small"
                            onClick={() => act(() => api.adminUpdateUser(u.id, { disabled: !u.disabled }))}
                          >
                            {u.disabled ? t("admin.activate") : t("admin.deactivate")}
                          </button>
                        )}
                        <button
                          className="secondary small"
                          title={t("admin.export_hint")}
                          onClick={() => exportUser(u)}
                        >
                          {t("admin.export")}
                        </button>
                        {u.id !== me?.id && (
                          <button className="danger small" onClick={() => remove(u)}>
                            {u.deletion_pending ? t("admin.delete_retry") : t("admin.delete")}
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </div>
      <PilotSettings ssoEnabled={config ? config.oidc_enabled : undefined} />
      <LegalLinksSettings />
      <RetentionSettings />
      <SystemCard />
    </>
  );
}
