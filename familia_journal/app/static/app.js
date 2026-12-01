(function () {
  // visionneuse : la photo entière ou la vidéo n'est demandée qu'au toucher
  var lb = document.getElementById("lb");
  if (lb) {
    var zone = lb.querySelector("div"), legende = lb.querySelector("p");
    var fermer = function () { lb.hidden = true; zone.textContent = ""; };
    document.addEventListener("click", function (ev) {
      var a = ev.target.closest && ev.target.closest("a[data-full]");
      if (a) {
        ev.preventDefault();
        var src = a.getAttribute("href"), video = /\.mp4($|\?)/i.test(src), m = document.createElement(video ? "video" : "img");
        if (video) { m.controls = true; m.autoplay = true; m.setAttribute("playsinline", ""); } else { m.alt = ""; }
        m.src = src; zone.textContent = ""; zone.appendChild(m);
        legende.textContent = a.getAttribute("data-legende") || ""; lb.hidden = false;
        return;
      }
      if (ev.target === lb || ev.target.closest("#lb button")) fermer();
    });
    document.addEventListener("keydown", function (ev) { if (ev.key === "Escape" && !lb.hidden) fermer(); });
  }
  // galerie : filtre par rubrique
  var puces = document.getElementById("puces");
  if (puces) puces.addEventListener("click", function (ev) {
    var b = ev.target.closest("button");
    if (!b) return;
    var f = b.getAttribute("data-f");
    puces.querySelectorAll("button").forEach(function (x) { x.classList.toggle("on", x === b); });
    document.querySelectorAll(".jour-galerie").forEach(function (s) {
      var n = 0;
      s.querySelectorAll(".tuile").forEach(function (t) {
        var ok = !f || (" " + t.getAttribute("data-r") + " ").indexOf(" " + f + " ") >= 0;
        t.hidden = !ok; if (ok) n++;
      });
      s.hidden = !n;
    });
  });
  // la bande des jours montre l'édition lue
  var on = document.querySelector(".jours a.on");
  if (on) on.parentNode.scrollLeft = on.offsetLeft - 120;
})();
