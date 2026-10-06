import { useEffect, useState } from "react";
import { api, ApiError, type AdminUser } from "../api";
import { useAuth } from "../auth";
import { useI18n } from "../i18n";

export default function Admin() {
  const { me } = useAuth();
  const { t } = useI18n();
  const [users, setUsers] = useState<AdminUser[]>([]);
  const [error, setError] = useState<string | null>(null);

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
    try {
      await fn();
      await load();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : t("account.err_generic"));
    }
  }

  return (
    <div className="card">
      <h2>{t("admin.title")}</h2>
      {error && <div className="alert error">{error}</div>}
      <div className="table-wrap">
        <table>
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
                <td>
                  {u.email}
                  {u.id === me?.id && <span className="small muted"> {t("admin.you")}</span>}
                </td>
                <td className="small muted">
                  {u.identity_provider === "keycloak" ? t("admin.source_sso") : t("admin.source_local")}
                </td>
                <td>
                  {u.role === "admin" ? (
                    <span className="badge role-admin">{t("admin.role_admin")}</span>
                  ) : (
                    t("admin.role_user")
                  )}
                </td>
                <td>{u.totp_enabled ? "✓" : "—"}</td>
                <td>{u.disabled ? <span className="badge failed">{t("admin.disabled")}</span> : t("admin.active")}</td>
                <td>
                  <div className="tag-list">
                    {u.identity_provider === "keycloak" ? (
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
                    <button
                      className="secondary small"
                      onClick={() => act(() => api.adminUpdateUser(u.id, { disabled: !u.disabled }))}
                    >
                      {u.disabled ? t("admin.activate") : t("admin.deactivate")}
                    </button>
                    {u.id !== me?.id && (
                      <button
                        className="danger small"
                        onClick={() =>
                          confirm(t("admin.delete_confirm", { email: u.email })) &&
                          act(() => api.adminDeleteUser(u.id))
                        }
                      >
                        {t("admin.delete")}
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
  );
}
