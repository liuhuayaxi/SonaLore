// Theme is already applied by the synchronous script in the page head.
const appearance = window.sharingNotesTheme;
const button = document.getElementById("auth-theme");
appearance?.apply();
if (button && appearance) button.onclick = () => appearance.choose(appearance.next());

if (document.documentElement.classList.contains("auth-login-document") && window.visualViewport) {
