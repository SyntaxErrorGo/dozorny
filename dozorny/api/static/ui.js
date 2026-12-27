// Единственный скрипт интерфейса. Без него всё читается и работает, с ним удобнее:
// копирование команды, местное время, живая карта и автообновление.
(function () {
  "use strict";

  // --- копирование команды из плейбука ---
  document.addEventListener("click", function (event) {
    var button = event.target.closest("[data-copy]");
    if (!button) return;
    var text = button.getAttribute("data-copy");
    var done = function () {
      if (button.hasAttribute("data-label")) return;  // второе нажатие подряд не должно запомнить «Скопировано» как подпись
      button.setAttribute("data-label", button.textContent);
      button.textContent = "Скопировано";
      setTimeout(function () {
        button.textContent = button.getAttribute("data-label");
        button.removeAttribute("data-label");
      }, 1500);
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

  // --- ссылка на раздел внутри свёрнутого блока раскрывает его: иначе переход ведёт в никуда ---
  function reveal() {
    var id = "";
    try { id = decodeURIComponent(location.hash.slice(1)); } catch (e) { return; }
    var target = id && document.getElementById(id);
    if (!target) return;
    var opened = false;
    for (var el = target; el; el = el.parentElement) {
      if (el.tagName === "DETAILS" && !el.open) { el.open = true; opened = true; }
    }
    if (opened) target.scrollIntoView({ block: "start" });
  }
  window.addEventListener("hashchange", reveal);

  // --- карта: подсветка соседей, отбор по подписи и карточка сервиса поверх схемы ---
  var hovered = null;  // сервис под курсором или в фокусе клавиатуры: { group, name }
  var picked = null;   // сервис, по которому нажали: его карточка открыта
  var only = null;     // отбор из подписи к карте: { pick: "kind", value: "docker" }

  function place(node) {
    var group = node.closest(".group");
    return group ? { group: group.getAttribute("data-group"), name: node.getAttribute("data-name") } : null;
  }
  function same(a, b) { return !!a && !!b && a.group === b.group && a.name === b.name; }
  function fits(node) {
    if (only.pick === "kind") return node.getAttribute("data-kind") === only.value;
    if (only.pick === "unwatched") return node.hasAttribute("data-unwatched");
    var state = node.getAttribute("data-state");
    return state === only.value || (only.value === "down" && state === "partial");
  }

  // Одна функция красит всю карту из трёх переменных выше. Её же зовёт автообновление: так подмена куска
  // страницы не сбрасывает ни наведение, ни выбранный сервис, ни отбор.
  function paint() {
    document.querySelectorAll(".group[data-group]").forEach(function (group) {
      var home = group.getAttribute("data-group");
      var centre = hovered && hovered.group === home ? hovered.name : picked && picked.group === home ? picked.name : null;
      var lit = {};
      var edges = group.querySelectorAll(".edge");
      if (centre !== null) lit[centre] = true;
      edges.forEach(function (edge) {
        var from = edge.getAttribute("data-from"), to = edge.getAttribute("data-to");
        var on = centre !== null && (from === centre || to === centre);
        if (on) { lit[from] = true; lit[to] = true; }
        edge.classList.toggle("lit", on);
        // наконечник стрелки красится отдельно от линии, поэтому у яркой стрелки свой наконечник
        var tip = edge.classList.contains("broken") ? "tip-bad" : on ? "tip-lit" : "tip";
        edge.setAttribute("marker-end", "url(#" + tip + ")");
      });
      group.querySelectorAll(".node").forEach(function (node) {
        var name = node.getAttribute("data-name");
        var on = centre !== null ? !!lit[name] : !!only && fits(node);
        if (centre === null && on) lit[name] = true;
        node.classList.toggle("lit", on);
        node.classList.toggle("picked", !!picked && picked.group === home && picked.name === name);
      });
      if (centre === null && only) {
        edges.forEach(function (edge) {
          edge.classList.toggle("lit", !!lit[edge.getAttribute("data-from")] && !!lit[edge.getAttribute("data-to")]);
        });
      }
      group.classList.toggle("focus", centre !== null || !!only);
    });
  }

  function hover(next) {
    if (same(hovered, next) || (!hovered && !next)) return;
    hovered = next;
    paint();
  }
  document.addEventListener("mouseover", function (event) {
    if (!event.target.closest) return;
    var node = event.target.closest(".node");
    if (node) hover(place(node));
    else if (hovered) hover(null);
  });
  document.addEventListener("focusin", function (event) {
    var node = event.target.closest && event.target.closest(".node");
    hover(node ? place(node) : null);
  });

  function closeCard() {
    picked = null;
    document.querySelectorAll(".inspector").forEach(function (panel) {
      panel.hidden = true;
      panel.textContent = "";
      panel.parentElement.classList.remove("open");
    });
    paint();
  }
  function openCard() {
    document.querySelectorAll(".group[data-group]").forEach(function (group) {
      var panel = group.querySelector(".inspector");
      if (!panel) return;
      var mine = picked && picked.group === group.getAttribute("data-group");
      var card = null, node = null;
      if (mine) {
        group.querySelectorAll(".svc[data-card]").forEach(function (el) {
          if (el.getAttribute("data-card") === picked.name) card = el;
        });
        group.querySelectorAll(".node").forEach(function (el) {
          if (el.getAttribute("data-name") === picked.name) node = el;
        });
      }
      panel.textContent = "";
      panel.hidden = !card;
      panel.parentElement.classList.toggle("open", !!card);
      if (!card) return;
      var close = document.createElement("button");
      close.type = "button";
      close.className = "close";
      close.textContent = "Закрыть";
      close.addEventListener("click", closeCard);
      var body = document.createElement("div");
      body.className = "svc";
      card.childNodes.forEach(function (child) { body.appendChild(child.cloneNode(true)); });
      panel.appendChild(close);
      panel.appendChild(body);
      if (node) {
        // карточка встаёт с той стороны листа, где нет выбранного сервиса, чтобы его не закрыть
        var box = node.getBoundingClientRect(), sheet = panel.parentElement.getBoundingClientRect();
        var roomy = box.right < sheet.right - panel.offsetWidth - 24;  // справа от сервиса карточке хватает места
        panel.classList.toggle("left", !roomy && box.left + box.width / 2 > sheet.left + sheet.width / 2);
      }
    });
  }
  document.addEventListener("click", function (event) {
    var node = event.target.closest && event.target.closest(".group[data-group] .node");
    if (!node || event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    var next = place(node);
    var group = node.closest(".group");
    if (!group.querySelector(".inspector") || !group.querySelector(".svc[data-card]")) return;  // карточки нет: ссылка ведёт на страницу сервиса
    event.preventDefault();
    if (same(picked, next)) { closeCard(); return; }
    picked = next;
    openCard();
    paint();
  });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && picked) closeCard();
  });

  // подсказка про наведение и нажатие правдива только со скриптом, поэтому без него её не видно
  document.querySelectorAll(".legend .tip").forEach(function (tip) { tip.hidden = false; });
  // на телефоне подпись к карте занимает целый экран, поэтому там она свёрнута, пока её не попросят
  var legend = document.getElementById("legend");
  if (legend && window.matchMedia && matchMedia("(max-width: 720px)").matches) legend.open = false;

  // подписи к карте становятся кнопками отбора
  document.querySelectorAll(".legend .pick").forEach(function (chip) {
    chip.setAttribute("role", "button");
    chip.setAttribute("tabindex", "0");
    chip.setAttribute("aria-pressed", "false");
    var toggle = function () {
      var mine = { pick: chip.getAttribute("data-pick"), value: chip.getAttribute("data-value") };
      var off = only && only.pick === mine.pick && only.value === mine.value;
      only = off ? null : mine;
      document.querySelectorAll(".legend .pick").forEach(function (other) {
        other.setAttribute("aria-pressed", String(other === chip && !off));
      });
      paint();
    };
    chip.addEventListener("click", toggle);
    chip.addEventListener("keydown", function (event) {
      if (event.key === "Enter" || event.key === " ") { event.preventDefault(); toggle(); }
    });
  });

  // --- автообновление: лента, карта и страница незаконченного расследования запрашивают сами себя ---
  // Подменяются только куски с пометкой data-fresh и только если они изменились.
  (function () {
    var main = document.querySelector("main[data-live]");
    if (!main || !window.fetch) return;
    var last = {};
    // запоминаем, что пришло с сервером, до любых правок страницы: тогда первый опрос ничего зря не перерисует
    document.querySelectorAll("[data-fresh]").forEach(function (el) { last[el.getAttribute("data-fresh")] = el.innerHTML; });

    // Подмена куска не должна сбивать то, с чем человек работает: раскрытые разделы,
    // прокрутку схемы вбок и фокус клавиатуры на сервисе.
    function swap(now, html) {
      var open = {}, scroll = [], focus = null;
      now.querySelectorAll("details[id]").forEach(function (el) { open[el.id] = el.open; });
      now.querySelectorAll(".scheme").forEach(function (el) { scroll.push(el.scrollLeft); });
      var active = document.activeElement;
      if (active && now.contains(active) && active.classList.contains("node")) focus = place(active);
      now.innerHTML = html;
      now.querySelectorAll("details[id]").forEach(function (el) { if (el.id in open) el.open = open[el.id]; });
      now.querySelectorAll(".scheme").forEach(function (el, i) { if (scroll[i]) el.scrollLeft = scroll[i]; });
      if (focus) {
        now.querySelectorAll(".node").forEach(function (el) { if (same(place(el), focus)) el.focus(); });
      }
    }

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
          swap(now, fresh.innerHTML);
          if (fresh.hasAttribute("data-mood")) now.setAttribute("data-mood", fresh.getAttribute("data-mood"));
          if (fresh.className !== now.className) now.className = fresh.className;
          changed = true;
        });
        if (changed) { localTimes(); openCard(); paint(); }
        if (!doc.querySelector("main[data-live]")) clearInterval(timer);  // расследование закончилось
      }).catch(function () {});
    }, 5000);
  })();

  localTimes();
  reveal();
})();
