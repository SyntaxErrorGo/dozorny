// Единственный скрипт интерфейса. Без него всё читается и работает, с ним удобнее:
// копирование команды, местное время в подсказке, вкладки и автообновление.
(function () {
  "use strict";

  var calm = window.matchMedia && matchMedia("(prefers-reduced-motion: reduce)").matches;

  // --- копирование команды из плейбука ---
  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-copy]");
    if (!button) return;
    var text = button.getAttribute("data-copy");
    var done = function () {
      var label = button.textContent;
      button.textContent = "Скопировано";
      setTimeout(function () { button.textContent = label; }, 1500);
    };
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).then(done);
      return;
    }
    // запасной путь для страницы, открытой по http внутри сети
    var area = document.createElement("textarea");
    area.value = text;
    area.style.position = "absolute";
    area.style.left = "-9999px";
    document.body.appendChild(area);
    area.select();
    try { document.execCommand("copy"); done(); } finally { document.body.removeChild(area); }
  });

  // --- время. Сервер отдаёт его в UTC, человеку показываем по его часам: «сегодня, 13:25» ---
  var MONTHS = ["янв", "фев", "мар", "апр", "мая", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"];
  function two(n) { return (n < 10 ? "0" : "") + n; }
  function localTimes() {
    var today = new Date(); today.setHours(0, 0, 0, 0);
    document.querySelectorAll("time[datetime]").forEach(function (el) {
      var at = new Date(el.getAttribute("datetime"));
      if (isNaN(at)) return;
      if (!el.hasAttribute("data-when")) { el.title = "по местному времени " + at.toLocaleString(); return; }
      var day = new Date(at); day.setHours(0, 0, 0, 0);
      var back = Math.round((today - day) / 86400000);
      var date = back === 0 ? "сегодня" : back === 1 ? "вчера" : at.getDate() + " " + MONTHS[at.getMonth()];
      el.textContent = date + ", " + two(at.getHours()) + ":" + two(at.getMinutes());
      el.title = el.getAttribute("datetime").slice(0, 19).replace("T", " ") + " UTC";
    });
  }

  // --- вкладки на странице расследования. Без скрипта разделы просто идут друг за другом ---
  function showTab(id) {
    var nav = document.querySelector("[data-tabs]");
    if (!nav) return false;
    var links = Array.prototype.slice.call(nav.querySelectorAll("a"));
    if (!links.length) return false;
    var known = links.some(function (a) { return a.hash === "#" + id; });
    if (!known) id = links[0].hash.slice(1);
    links.forEach(function (a) {
      var on = a.hash === "#" + id;
      if (on) a.setAttribute("aria-current", "true"); else a.removeAttribute("aria-current");
      var panel = document.getElementById(a.hash.slice(1));
      if (panel) panel.hidden = !on;
    });
    nav.closest("main").classList.add("tabbed");
    return known;
  }
  document.addEventListener("click", function (event) {
    var link = event.target.closest('a[href^="#"]');
    if (!link || !document.querySelector("[data-tabs]")) return;
    var id = link.hash.slice(1);
    var panel = document.getElementById(id);
    if (!panel || !panel.classList.contains("panel")) return;
    event.preventDefault();
    showTab(id);
    history.replaceState(null, "", "#" + id);
    if (!link.closest("[data-tabs]")) document.querySelector("[data-tabs]").scrollIntoView({ block: "start" });
  });
  window.addEventListener("hashchange", function () { showTab(location.hash.slice(1)); });

  // --- автообновление: лента и страница незаконченного расследования запрашивают сами себя ---
  // Подменяются только куски с пометкой data-fresh и только если они изменились.
  (function () {
    var main = document.querySelector("main[data-live]");
    if (!main || !window.fetch) return;
    var last = {};
    // запоминаем, что пришло с сервером, до любых правок страницы: тогда первый опрос ничего зря не перерисует
    document.querySelectorAll("[data-fresh]").forEach(function (el) { last[el.getAttribute("data-fresh")] = el.innerHTML; });
    var timer = setInterval(function () {
      if (document.hidden) return;
      fetch(location.href, { credentials: "same-origin" }).then(function (r) {
        if (!r.ok || r.redirected) return null;  // сессия кончилась или страница пропала: оставляем как есть
        return r.text();
      }).then(function (html) {
        if (!html) return;
        var doc = new DOMParser().parseFromString(html, "text/html");
        var changed = false;
        doc.querySelectorAll("[data-fresh]").forEach(function (fresh) {
          var key = fresh.getAttribute("data-fresh");
          var now = document.querySelector('[data-fresh="' + key + '"]');
          if (!now || last[key] === fresh.innerHTML) return;
          last[key] = fresh.innerHTML;
          now.innerHTML = fresh.innerHTML;
          if (fresh.hasAttribute("data-mood")) now.setAttribute("data-mood", fresh.getAttribute("data-mood"));
          changed = true;
        });
        if (changed) { localTimes(); showTab(location.hash.slice(1)); }
        if (!doc.querySelector("main[data-live]")) clearInterval(timer);  // расследование закончилось
      }).catch(function () {});
    }, 5000);
  })();

  localTimes();
  showTab(location.hash.slice(1));
})();
