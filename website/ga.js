// Google Analytics 4 for the Deskvert website. Only the website: the app itself sends nothing (see PRIVACY.md).
// ID is the Measurement ID of the website's GA4 web data stream (it starts with G-). Left empty, nothing loads.
(function () {
  var ID = "G-TB6EX98N1V";
  var HOST = "deskvert-website.vercel.app"; // count the live site only, not Vercel previews or a local copy
  if (!/^G-[A-Z0-9]+$/.test(ID) || location.hostname !== HOST) return;
  if (navigator.globalPrivacyControl || navigator.doNotTrack === "1" || window.doNotTrack === "1") return;

  window.dataLayer = window.dataLayer || [];
  window.gtag = function () { window.dataLayer.push(arguments); };
  window.gtag("js", new Date());
  window.gtag("config", ID);
  var s = document.createElement("script");
  s.async = true;
  s.src = "https://www.googletagmanager.com/gtag/js?id=" + encodeURIComponent(ID);
  document.head.appendChild(s);

  // "download_click": every Download for Windows button, so the report shows which pages lead to a download
  document.addEventListener("click", function (ev) {
    var a = ev.target.closest && ev.target.closest('a[href*="github.com/syedtaj7/DeskVert/releases"]');
    if (a) window.gtag("event", "download_click", { link_url: a.href, page_path: location.pathname });
  }, true);
})();
