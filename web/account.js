const dialog = $("account-dialog");
let account = null;
let registering = false;
let upgradeAfterAuth = false;

async function api(path, data) {
  const response = await fetch(path, data === undefined ? {cache: "no-store"} : {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(data)
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error || "Request failed.");
  return result;
}

function authMode(create) {
  registering = create;
  $("auth-title").textContent = account ? "My account" : create ? "Create account" : "Sign in";
  $("auth-submit").textContent = create ? "Create account" : "Sign in";
  $("auth-switch").textContent = create ? "Already have an account? Sign in" : "Create an account";
  $("auth-form").elements.password.autocomplete = create ? "new-password" : "current-password";
  $("auth-status").hidden = true;
}

function openAccount(create = false) {
  if (busy) return;
  authMode(create);
  if (!dialog.open) dialog.showModal();
}

async function loadLibrary() {
  if (!account) return;
  $("library-status").textContent = "Loading videos…";
  try {
    const videos = await api("/api/videos");
    $("library-status").textContent = videos.length ? "" : "No available videos yet.";
    $("video-list").replaceChildren(...videos.map(video => {
      const row = document.createElement("article");
      row.className = "video-row";
      const info = document.createElement("div");
      const title = document.createElement("strong");
      title.textContent = video.filename;
      const detail = document.createElement("p");
      detail.textContent = video.saved ? "Saved" : `Expires ${new Date(video.expires_at).toLocaleString()}`;
      info.append(title, detail);
      const preview = document.createElement("a");
      preview.href = `/api/jobs/${video.id}/video`;
      preview.target = "_blank";
      preview.rel = "noopener";
      preview.textContent = "Play";
      const link = document.createElement("a");
      link.href = `/api/jobs/${video.id}/video?${new URLSearchParams({download: video.filename.replace(/\.[^.]+$/, "") + "-stabilized.mp4"})}`;
      link.textContent = "Download";
      const remove = document.createElement("button");
      remove.className = "compare";
      remove.textContent = "Delete";
      remove.onclick = async () => {
        if (!confirm("Delete this video permanently?")) return;
        try { await api(`/api/jobs/${video.id}/delete`, {}); await loadLibrary(); }
        catch (error) { $("library-status").textContent = error.message; }
      };
      row.append(info, preview, link, remove);
      return row;
    }));
  } catch (error) { $("library-status").textContent = error.message; }
}

async function refreshAccount() {
  try {
    const status = await api("/api/account");
    account = status.account;
    $("quota").textContent = status.limit === null ? "Pro · Unlimited videos" : account ? `Free · ${Math.max(0, status.limit - status.used)} of 5 videos remaining this month (UTC)` : `${Math.max(0, 1 - status.used)} of 1 guest video remaining · Create an account for 5 per month`;
    $("account-button").textContent = account ? "My account" : "Sign in";
    $("admin-link").hidden = !account?.is_admin;
    $("retention").hidden = !account;
    $("library").hidden = !account;
    $("auth-form").hidden = !!account;
    $("account-details").hidden = !account;
    $("free-plan").hidden = !!account;
    $("pro-plan").disabled = Boolean(account?.pro);
    $("pro-plan").textContent = account?.pro ? "Pro active" : account?.upgrade_requested_at ? "Continue on WhatsApp" : "Upgrade via WhatsApp";
    $("plan-status").textContent = account?.upgrade_requested_at && !account.pro
      ? "Awaiting payment verification by an administrator."
      : "";
    $("account-email").textContent = account?.email || "";
    $("account-plan").textContent = account?.pro ? `Pro until ${new Date(account.pro_until).toLocaleDateString()}` : "Free plan";
    if (account) await loadLibrary();
  } catch (error) { $("quota").textContent = error.message; }
}

async function requestPro() {
  if (busy || account?.pro) return;
  if (!account) { upgradeAfterAuth = true; openAccount(true); return; }
  $("pro-plan").disabled = true;
  try {
    await api("/api/upgrade", {});
    $("plan-status").textContent = "Awaiting payment verification by an administrator.";
    $("pro-plan").textContent = "Continue on WhatsApp";
    $("pro-plan").disabled = false;
    const message = `Halo, saya ingin upgrade SteadyFrame ke Pro (Rp59.000/bulan).\nEmail akun: ${account.email}\nMohon informasi pembayaran dan aktivasi. Terima kasih.`;
    window.location.assign(`https://wa.me/6282227486067?text=${encodeURIComponent(message)}`);
  } catch (error) {
    $("plan-status").textContent = error.message;
    $("pro-plan").disabled = false;
  }
}

$("account-button").onclick = () => openAccount();
$("free-plan").onclick = () => openAccount(true);
$("pro-plan").onclick = requestPro;
$("close-account").onclick = () => { upgradeAfterAuth = false; dialog.close(); };
dialog.addEventListener("cancel", () => { upgradeAfterAuth = false; });
$("auth-switch").onclick = () => authMode(!registering);
$("refresh-library").onclick = loadLibrary;
$("auth-form").onsubmit = async event => {
  event.preventDefault();
  const submit = $("auth-submit");
  submit.disabled = true;
  try {
    const fields = Object.fromEntries(new FormData(event.target));
    await api(registering ? "/api/register" : "/api/login", fields);
    event.target.reset();
    dialog.close();
    await refreshAccount();
    if (upgradeAfterAuth) { upgradeAfterAuth = false; await requestPro(); }
  } catch (error) {
    $("auth-status").textContent = error.message;
    $("auth-status").hidden = false;
  } finally { submit.disabled = false; }
};
$("logout").onclick = async () => {
  try { await api("/api/logout", {}); clearResult(); dialog.close(); document.querySelector("input[name=retention][value=temporary]").checked = true; await refreshAccount(); }
  catch (error) { $("auth-status").textContent = error.message; $("auth-status").hidden = false; }
};
window.addEventListener("video-updated", refreshAccount);
window.addEventListener("pageshow", event => { if (event.persisted) refreshAccount(); });
refreshAccount();
