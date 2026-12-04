import { useEffect, useState } from "react";
import { api, ApiError, type AdminUser, type DeletionPending } from "../api";
import { useAuth } from "../auth";
import RetentionSettings from "../components/RetentionSettings";
import { formatDate } from "../format";
import { useI18n } from "../i18n";
import { startDownload } from "../navigation";

export default function Admin() {
  const { me } = useAuth();
  const { t } = useI18n();
  const [users, setUsers] = useState<AdminUser[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [info, setInfo] = useState<string | null>(null);

  async function load() {
    try {
      setUsers(await api.adminUsers());
    } catch (e) {
      setError(e instanceof ApiError ? e.message : t("admin.load_error"));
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
      setError(e instanceof ApiError ? e.message : t("account.err_generic"));
    }
  }

  function confirmDelete(u: AdminUser): boolean {
    let text = t("admin.delete_confirm", { email: u.email });
    if (u.identity_provider === "keycloak") text += "\n\n" + t("admin.delete_confirm_sso");
    return confirm(text);
  }

  async function remove(u: AdminUser) {
    if (!confirmDelete(u)) return;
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
      setError(e instanceof ApiError ? e.message : t("account.err_generic"));
    }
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
      setError(e instanceof ApiError ? e.message : t("account.err_generic"));
    }
  }

  return (
    <>
      <div className="card">
        <h2>{t("admin.title")}</h2>
        {error && <div className="alert error">{error}</div>}
        {info && <div className="alert info">{info}</div>}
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
              {users.map((u) => (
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
                      <span className="badge canceled" title={t("admin.deletion_pending_hint")}>
                        {t("admin.deletion_pending")}
                      </span>
                    ) : u.disabled ? (
                      <span className="badge failed">{t("admin.disabled")}</span>
                    ) : (
                      <span className="cell-lines">
                        <span>{t("admin.active")}</span>
                        {u.inactive_deletion_at && (
                          <span className="deletion-note" title={t("admin.inactive_deletion_hint")}>
                            {t("admin.inactive_deletion", { date: formatDate(u.inactive_deletion_at) })}
                          </span>
                        )}
                      </span>
                    )}
                  </td>
                  <td data-label={t("admin.col_actions")}>
                    <div className="tag-list">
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
                      {!u.deletion_pending && (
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
      </div>
      <RetentionSettings />
    </>
  );
}
