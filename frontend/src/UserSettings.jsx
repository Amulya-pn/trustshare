import { useCallback, useEffect, useRef, useState } from "react";
import { useLocation, useNavigate } from "react-router-dom";
import { cancelAccountDeletionRequest, exportAccountData, getAccountDeletionRequest, getAccountSettings, getApiErrorMessage, getStorageSummary, resetUserPreferences, startGoogleLink, submitAccountDeletionRequest, updateAccountProfile, updateUserPreferences } from "./api";

const DEFAULTS = {
  appearance: { theme: "dark", density: "comfortable", sidebar_collapsed: false },
  notifications: { in_app: { sharing: true, collaboration: true, expirations: true } },
  files: { view: "list", sort_by: "created_at", sort_direction: "desc", confirm_delete: true },
  accessibility: { reduce_motion: null, text_scale: 100, high_contrast: false },
};
const CATEGORIES = ["Profile & Account", "Appearance", "Notifications", "File Preferences", "Accessibility", "Storage & Data"];

function SettingsConfirmDialog({ dialog, busy, error, onCancel, onConfirm }) {
  const dialogRef = useRef(null);
  const cancelRef = useRef(null);
  useEffect(() => {
    const previous = document.activeElement;
    cancelRef.current?.focus();
    const onKeyDown = (event) => {
      if (event.key === "Escape" && !busy) { event.preventDefault(); onCancel(); }
      if (event.key !== "Tab") return;
      const controls = [...(dialogRef.current?.querySelectorAll("button:not(:disabled)") || [])];
      if (event.shiftKey && document.activeElement === controls[0]) { event.preventDefault(); controls.at(-1)?.focus(); }
      else if (!event.shiftKey && document.activeElement === controls.at(-1)) { event.preventDefault(); controls[0]?.focus(); }
    };
    document.addEventListener("keydown", onKeyDown);
    return () => { document.removeEventListener("keydown", onKeyDown); if (previous?.isConnected) previous.focus(); };
  }, [busy, onCancel]);
  if (!dialog) return null;
  return <div className="ts-dialog-backdrop account-settings-dialog-backdrop"><section className="ts-dialog account-settings-dialog" role="alertdialog" aria-modal="true" aria-labelledby="settings-confirm-title" aria-describedby="settings-confirm-description" ref={dialogRef} tabIndex={-1}>
    <span className="ts-dialog-eyebrow">CONFIRM ACTION</span><h2 id="settings-confirm-title">{dialog.title}</h2><p id="settings-confirm-description">{dialog.description}</p>
    {error && <p className="settings-confirm-error" role="alert">{error}</p>}
    <div className="ts-dialog-actions"><button type="button" className="ts-dialog-cancel" onClick={onCancel} disabled={busy} ref={cancelRef}>Cancel</button><button type="button" className={dialog.destructive ? "ts-dialog-confirm trash-dialog-delete" : "ts-dialog-confirm"} onClick={onConfirm} disabled={busy}>{busy ? "Working…" : dialog.confirmLabel}</button></div>
  </section></div>;
}

export default function UserSettingsPage() {
  const location = useLocation();
  const navigate = useNavigate();
  const [category, setCategory] = useState(CATEGORIES[0]);
  const [profile, setProfile] = useState(null);
  const [name, setName] = useState("");
  const [providers, setProviders] = useState([]);
  const [preferences, setPreferences] = useState(DEFAULTS);
  const [storage, setStorage] = useState(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [linkingGoogle, setLinkingGoogle] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [deletionRequest, setDeletionRequest] = useState(null);
  const [deleteConfirmation, setDeleteConfirmation] = useState("");
  const [deletePassword, setDeletePassword] = useState("");
  const [confirmation, setConfirmation] = useState(null);
  const [confirmationError, setConfirmationError] = useState("");

  const refresh = useCallback(async () => {
    const [accountResult, storageResult, deletionResult] = await Promise.allSettled([getAccountSettings(), getStorageSummary(), getAccountDeletionRequest()]);
    if (accountResult.status === "fulfilled") {
      const result = accountResult.value;
      setProfile(result.profile); setName(result.profile.full_name); setProviders(result.connected_providers || []);
      setPreferences({ ...DEFAULTS, ...result.preferences, notifications: { ...DEFAULTS.notifications, ...result.preferences?.notifications, in_app: { ...DEFAULTS.notifications.in_app, ...result.preferences?.notifications?.in_app } } });
    } else setError(getApiErrorMessage(accountResult.reason) || "Account settings could not be loaded.");
    if (storageResult.status === "fulfilled") setStorage(storageResult.value);
    if (deletionResult.status === "fulfilled") setDeletionRequest(deletionResult.value.request || null);
    setLoading(false);
  }, []);
  useEffect(() => { void Promise.resolve().then(refresh); }, [refresh]);
  useEffect(() => {
    const result = new URLSearchParams(location.search).get("google_link");
    if (!result) return;

    navigate(location.pathname, { replace: true, state: { googleLinkResult: result } });
  }, [location.pathname, location.search, navigate, refresh]);
  useEffect(() => {
    const root = document.documentElement;
    root.dataset.tsDensity = preferences.appearance.density;
    root.dataset.tsSidebar = preferences.appearance.sidebar_collapsed ? "collapsed" : "expanded";
    root.dataset.tsMotion = preferences.accessibility.reduce_motion === null ? "system" : preferences.accessibility.reduce_motion ? "reduced" : "full";
    root.dataset.tsContrast = preferences.accessibility.high_contrast ? "high" : "normal";
    root.style.setProperty("--ts-user-text-scale", `${preferences.accessibility.text_scale}%`);
  }, [preferences]);

  async function savePreferences(next, message = "Preference saved.") {
    setBusy(true); setError(""); setNotice("");
    try { const response = await updateUserPreferences(next); setPreferences(response.preferences); window.dispatchEvent(new CustomEvent("trustshare-preferences-updated", { detail: response.preferences })); setNotice(message); }
    catch (err) { setError(getApiErrorMessage(err) || "Preferences could not be saved."); }
    finally { setBusy(false); }
  }
  async function saveProfile(event) {
    event.preventDefault(); setBusy(true); setError(""); setNotice("");
    try { const updated = await updateAccountProfile(name); setProfile((current) => ({ ...current, full_name: updated.full_name })); setName(updated.full_name); setNotice("Profile updated."); }
    catch (err) { setError(getApiErrorMessage(err) || "Profile could not be updated."); }
    finally { setBusy(false); }
  }
  async function connectGoogle() {
    setError(""); setNotice(""); setLinkingGoogle(true);
    try { await startGoogleLink(); }
    catch (err) { setError(getApiErrorMessage(err) || "Google account linking could not be started. Please try again."); setLinkingGoogle(false); }
  }
  async function downloadExport() {
    setBusy(true); setError(""); setNotice("");
    try { const blob = await exportAccountData(); const url = URL.createObjectURL(blob); const link = document.createElement("a"); link.href = url; link.download = "trustshare-account-export.json"; link.click(); URL.revokeObjectURL(url); setNotice("Your account data export was downloaded."); }
    catch (err) { setError(getApiErrorMessage(err) || "Data export could not be created."); }
    finally { setBusy(false); }
  }
  async function submitDeletionRequest(event) {
    event.preventDefault();
    if (deleteConfirmation !== "DELETE") return;
    setConfirmationError("");
    setConfirmation({ kind: "request", title: "Submit deletion request?", description: "This sends your request for manual review. Your account and files will not be deleted now.", confirmLabel: "Submit request", destructive: true });
  }
  async function cancelDeletionRequest() {
    if (!deletionRequest) return;
    setConfirmationError("");
    setConfirmation({ kind: "cancel", title: "Cancel deletion request?", description: "The pending manual-review request will be marked as cancelled.", confirmLabel: "Cancel request", destructive: true });
  }

  async function confirmSettingsAction() {
    if (!confirmation || busy) return;
    setBusy(true); setError(""); setNotice(""); setConfirmationError("");
    try {
      if (confirmation.kind === "request") {
        const result = await submitAccountDeletionRequest({ confirmation: deleteConfirmation, ...(profile?.password_configured ? { current_password: deletePassword } : {}) });
        setDeletionRequest({ request_id: result.request_id, status: result.status, requested_at: new Date().toISOString() }); setDeleteConfirmation(""); setDeletePassword(""); setNotice(result.message);
      } else if (confirmation.kind === "cancel") {
        await cancelAccountDeletionRequest(deletionRequest.request_id); setDeletionRequest(null); setNotice("Deletion request cancelled.");
      } else if (confirmation.kind === "reset") {
        const result = await resetUserPreferences(); setPreferences(result.preferences); window.dispatchEvent(new CustomEvent("trustshare-preferences-updated", { detail: result.preferences })); setNotice("Preferences restored to defaults.");
      }
      setConfirmation(null);
    } catch (err) {
      setConfirmationError(getApiErrorMessage(err) || "The requested action could not be completed.");
    } finally { setBusy(false); }
  }

  const updateGroup = (group, patch) => savePreferences({ ...preferences, [group]: { ...preferences[group], ...patch } });
  const updateNotification = (key, value) => savePreferences({ ...preferences, notifications: { ...preferences.notifications, in_app: { ...preferences.notifications.in_app, [key]: value } } });
  const reset = () => { setConfirmationError(""); setConfirmation({ kind: "reset", title: "Reset preferences?", description: "Your saved appearance, notification, file, and accessibility preferences will return to TrustShare defaults.", confirmLabel: "Reset preferences", destructive: false }); };

  const closeConfirmation = useCallback(() => { if (busy) return; setConfirmation(null); setConfirmationError(""); }, [busy]);
  const googleLinkResult = location.state?.googleLinkResult
    || new URLSearchParams(location.search).get("google_link");
  const googleLinkNotice = googleLinkResult === "success"
    ? "Google was connected to your TrustShare account successfully."
    : googleLinkResult === "cancelled"
      ? "Google account linking was cancelled. No account changes were made."
      : "";
  const googleLinkError = googleLinkResult === "already_linked"
    ? "That Google account is already connected to another TrustShare account."
    : googleLinkResult && !["success", "cancelled"].includes(googleLinkResult)
      ? "Google account linking could not be completed. Please try again."
      : "";

  const toggle = (label, checked, onChange, disabled = false) => <label className="settings-switch-row" key={label}><span>{label}</span><input type="checkbox" checked={checked} disabled={busy || disabled} onChange={(event) => onChange(event.target.checked)} /><i aria-hidden="true" /></label>;
  return <main className="insights-page settings-center">
    <div className="insights-heading"><div><span className="insights-eyebrow">YOUR WORKSPACE</span><h1>Settings Center</h1><p>Manage your account and workspace preferences.</p></div><button type="button" className="button" onClick={() => { setLoading(true); setError(""); refresh(); }} disabled={loading || busy}>Refresh</button></div>
    {(error || googleLinkError) && <div className="insight-error" role="alert">{error || googleLinkError}</div>}{(notice || googleLinkNotice) && <p className="settings-success" role="status">{notice || googleLinkNotice}</p>}
    <div className="settings-layout"><nav className="settings-nav" aria-label="Settings categories">{CATEGORIES.map((item) => <button type="button" key={item} className={category === item ? "is-active" : ""} aria-current={category === item ? "page" : undefined} onClick={() => setCategory(item)}>{item}</button>)}<button type="button" className="settings-reset" disabled={busy || loading} onClick={reset}>Reset preferences</button></nav>
      <section className="settings-content" aria-live="polite">{loading ? <p className="insight-empty" role="status">Loading your settings…</p> : <>
        {category === "Profile & Account" && <><div className="settings-section-title"><h2>Profile & Account</h2><p>Update basic profile information and review sign-in providers.</p></div><form className="settings-form" onSubmit={saveProfile}><label>Full name<input value={name} minLength="2" maxLength="100" required onChange={(event) => setName(event.target.value)} /></label><label>Email address<input value={profile?.email || ""} readOnly aria-describedby="email-readonly-note" /></label><small id="email-readonly-note" className="settings-hint">Email changes require a verification workflow that is not available in this build.</small><div className="settings-readonly-grid"><p><span>Role</span><strong>{profile?.role || "Unavailable"}</strong></p><p><span>Account created</span><strong>{profile?.created_at ? new Date(profile.created_at).toLocaleDateString() : "Unavailable"}</strong></p><p><span>Account status</span><strong>{profile?.status || "Unavailable"}</strong></p></div><div className="settings-provider-list"><h3>Connected sign-in providers</h3>{providers.length ? providers.map((provider) => <span className="settings-provider" key={provider}>{provider}</span>) : <p>No external provider is connected.</p>}{providers.some((provider) => String(provider).toLowerCase() === "google") || String(profile?.auth_provider || "").toLowerCase() === "google" ? <p role="status">Google sign-in is connected to this account.</p> : <div className="settings-provider-connect"><p>Connect Google to sign in to this same TrustShare account.</p><button type="button" className="button button-primary" onClick={connectGoogle} disabled={busy || linkingGoogle}>{linkingGoogle ? "Connecting to Google…" : "Connect Google"}</button></div>}</div><button className="button button-primary" disabled={busy || name.trim() === profile?.full_name}>{busy ? "Saving…" : "Save profile"}</button></form></>}
        {category === "Appearance" && <><div className="settings-section-title"><h2>Appearance</h2><p>Adjust density while keeping TrustShare’s supported dark theme.</p></div><div className="settings-control-row"><label htmlFor="density">Interface density</label><select id="density" value={preferences.appearance.density} disabled={busy} onChange={(event) => updateGroup("appearance", { density: event.target.value })}><option value="comfortable">Comfortable</option><option value="compact">Compact</option></select></div><div className="settings-control-row"><span>Theme</span><strong>Dark · Supported</strong></div>{toggle("Use a compact sidebar", preferences.appearance.sidebar_collapsed, (value) => updateGroup("appearance", { sidebar_collapsed: value }))}</>}
        {category === "Notifications" && <><div className="settings-section-title"><h2>In-app notifications</h2><p>Choose optional collaboration notifications. Security-critical alerts remain enabled.</p></div>{toggle("Sharing invitations and access changes", preferences.notifications.in_app.sharing, (value) => updateNotification("sharing", value))}{toggle("Collaboration and file activity", preferences.notifications.in_app.collaboration, (value) => updateNotification("collaboration", value))}{toggle("Share expiration reminders", preferences.notifications.in_app.expirations, (value) => updateNotification("expirations", value))}<p className="settings-hint">Email delivery preferences are not separately configurable. Sharing invitations and recovery emails follow their existing workflows.</p></>}
        {category === "File Preferences" && <><div className="settings-section-title"><h2>File Preferences</h2><p>Set defaults for file lists and deletion confirmation.</p></div><div className="settings-control-row"><label htmlFor="view-pref">Default view</label><select id="view-pref" value={preferences.files.view} disabled={busy} onChange={(event) => updateGroup("files", { view: event.target.value })}><option value="list">List</option><option value="grid">Grid</option></select></div><div className="settings-control-row"><label htmlFor="sort-pref">Default sorting</label><select id="sort-pref" value={preferences.files.sort_by} disabled={busy} onChange={(event) => updateGroup("files", { sort_by: event.target.value })}><option value="created_at">Date created</option><option value="name">Name</option><option value="size">Size</option></select></div><div className="settings-control-row"><label htmlFor="direction-pref">Sort direction</label><select id="direction-pref" value={preferences.files.sort_direction} disabled={busy} onChange={(event) => updateGroup("files", { sort_direction: event.target.value })}><option value="desc">Descending</option><option value="asc">Ascending</option></select></div>{toggle("Confirm before moving files to Trash", preferences.files.confirm_delete, (value) => updateGroup("files", { confirm_delete: value }))}</>}
        {category === "Accessibility" && <><div className="settings-section-title"><h2>Accessibility</h2><p>Choose motion, text size, and contrast preferences for this workspace.</p></div><div className="settings-control-row"><label htmlFor="motion-pref">Motion</label><select id="motion-pref" value={preferences.accessibility.reduce_motion === null ? "system" : preferences.accessibility.reduce_motion ? "reduced" : "full"} disabled={busy} onChange={(event) => updateGroup("accessibility", { reduce_motion: event.target.value === "system" ? null : event.target.value === "reduced" })}><option value="system">Follow device setting</option><option value="reduced">Reduce motion</option><option value="full">Allow motion</option></select></div><div className="settings-control-row"><label htmlFor="text-scale">Text size</label><select id="text-scale" value={preferences.accessibility.text_scale} disabled={busy} onChange={(event) => updateGroup("accessibility", { text_scale: Number(event.target.value) })}><option value="90">90%</option><option value="100">100%</option><option value="110">110%</option><option value="120">120%</option></select></div>{toggle("High contrast", preferences.accessibility.high_contrast, (value) => updateGroup("accessibility", { high_contrast: value }))}<p className="settings-hint">Keyboard navigation and visible focus indicators are supported by default.</p></>}
        {category === "Storage & Data" && <><div className="settings-section-title"><h2>Storage & Data</h2><p>Review your current quota and export a safe copy of account metadata.</p></div>{storage ? <div className="settings-readonly-grid"><p><span>Storage used</span><strong>{formatBytes(storage.used_bytes)}</strong></p><p><span>Quota</span><strong>{formatBytes(storage.total_bytes)}</strong></p><p><span>Available</span><strong>{formatBytes(storage.remaining_bytes)}</strong></p><p><span>Files</span><strong>{storage.file_count}</strong></p></div> : <p className="insight-error">Storage information is currently unavailable.</p>}<div className="settings-data-actions"><button type="button" className="button button-primary" disabled={busy} onClick={downloadExport}>{busy ? "Preparing…" : "Download account data"}</button><p className="settings-hint">The export includes profile details, preferences, owned file/folder metadata, shares you created, and recent activity. It excludes file contents, passwords, tokens, encryption keys, and network addresses.</p></div><div className="security-unavailable"><strong>Account deletion request · Manual review</strong><p>Submitting a request does not delete your account or files. An operator must review ownership and shared-data consequences before any deletion.</p>{deletionRequest ? <div className="settings-deletion-state"><span>Request {deletionRequest.request_id} · Awaiting manual review</span><button type="button" disabled={busy} onClick={cancelDeletionRequest}>Cancel request</button></div> : profile?.password_configured ? <form className="settings-form" onSubmit={submitDeletionRequest}><label>Type DELETE to request review<input value={deleteConfirmation} onChange={(event) => setDeleteConfirmation(event.target.value)} minLength="6" maxLength="6" required autoComplete="off" /></label><label>Current password<input type="password" value={deletePassword} onChange={(event) => setDeletePassword(event.target.value)} required autoComplete="current-password" /></label><button className="button" disabled={busy || deleteConfirmation !== "DELETE"}>{busy ? "Submitting…" : "Submit deletion request"}</button></form> : <p role="note" className="settings-hint">This account has no password-based reauthentication method. For security, an account-deletion request cannot be submitted from this OAuth session. Contact TrustShare support to request manual review.</p>}</div></>}
      </>}</section></div>
    {confirmation && <SettingsConfirmDialog dialog={confirmation} busy={busy} error={confirmationError} onCancel={closeConfirmation} onConfirm={confirmSettingsAction} />}
  </main>;
}

function formatBytes(value = 0) { const bytes = Number(value) || 0; if (bytes < 1024) return `${bytes} B`; const unit = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), 4); return `${(bytes / 1024 ** unit).toFixed(1)} ${["B", "KB", "MB", "GB", "TB"][unit]}`; }
