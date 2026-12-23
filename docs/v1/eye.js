/*
 * dozor: глаз из символов.
 * Глаз не картинка. Каждый кадр считается поле яркости (веки, склера, радужка,
 * зрачок, блик), потом каждая ячейка сетки превращается в символ нужной плотности.
 * Зависимостей нет.
 */
(() => {
  'use strict';

  const hero = document.getElementById('hero');
  const cv = document.getElementById('eye');
  const glowCv = document.getElementById('glow');
  const copy = hero.querySelector('.copy');
  const ctx = cv.getContext('2d');
  const gctx = glowCv.getContext('2d');
  const reduce = matchMedia('(prefers-reduced-motion: reduce)').matches;

  const FONT = '"JetBrains Mono", "JetBrainsMono Nerd Font", ui-monospace, "DejaVu Sans Mono", Menlo, Consolas, monospace';
  const RED = 'rgb(255,42,26)';
  const HOT = 'rgb(255,176,150)';

  // символы-кандидаты для шкалы плотности, реальная плотность меряется по шрифту
  const CANDIDATES = ".':-~=+*#%$@";
  const EDGE = '-|/\\_';
  const DIRMAP = [0, 3, 1, 2]; // 0, 45, 90, 135 градусов: - \\ | /
  const WORD = 'dozor';
  const LEVELS = 10;

  // геометрия глаза, в долях полуширины глаза
  const AU = 0.355;         // высота верхнего века
  const AL = 0.325;          // глубина нижнего века
  const RE = 0.92;           // радиус глазного яблока
  const RE2 = RE * RE;
  const EY0 = -0.02;         // центр яблока по вертикали
  const RI = 0.35;          // видимый радиус радужки
  const IRIS_A = Math.asin(RI / RE);
  const COS_A = Math.cos(IRIS_A);

  const clamp = (v, a, b) => (v < a ? a : v > b ? b : v);
  const sq = (v) => v * v;
  const smooth = (a, b, v) => {
    const t = clamp((v - a) / (b - a), 0, 1);
    return t * t * (3 - 2 * t);
  };

  function hash3(x, y, z) {
    let h = Math.imul(x, 374761393) ^ Math.imul(y, 668265263) ^ Math.imul(z, 1274126177);
    h = Math.imul(h ^ (h >>> 13), 1274126177);
    return ((h ^ (h >>> 16)) >>> 0) / 4294967296;
  }

  function n3(x, y, z) {
    const xi = Math.floor(x), yi = Math.floor(y), zi = Math.floor(z);
    let fx = x - xi, fy = y - yi, fz = z - zi;
    fx = fx * fx * (3 - 2 * fx);
    fy = fy * fy * (3 - 2 * fy);
    fz = fz * fz * (3 - 2 * fz);
    const a = hash3(xi, yi, zi), b = hash3(xi + 1, yi, zi);
    const c = hash3(xi, yi + 1, zi), d = hash3(xi + 1, yi + 1, zi);
    const e = hash3(xi, yi, zi + 1), f = hash3(xi + 1, yi, zi + 1);
    const g = hash3(xi, yi + 1, zi + 1), h = hash3(xi + 1, yi + 1, zi + 1);
    const x1 = a + (b - a) * fx, x2 = c + (d - c) * fx;
    const x3 = e + (f - e) * fx, x4 = g + (h - g) * fx;
    const y1 = x1 + (x2 - x1) * fy, y2 = x3 + (x4 - x3) * fy;
    return y1 + (y2 - y1) * fz;
  }

  const upShape = (x) => {
    const xs = x + 0.07 * (1 - x * x);
    const a = 1 - Math.pow(Math.abs(xs), 2.3);
    return a > 0 ? Math.pow(a, 0.72) : 0;
  };
  const loShape = (x) => {
    const xs = x - 0.1 * (1 - x * x);
    const a = 1 - Math.pow(Math.abs(xs), 2.0);
    return a > 0 ? Math.pow(a, 0.85) : 0;
  };
  const lidBase = (x) => -0.045 * x;

  // ---------- надпись dozor, набрана символами вручную ----------
  const GLYPHS = {
    d: [
      '         88',
      '         88',
      '         88',
      ' ,adPPYb,88',
      'a8"    `Y88',
      '8b       88',
      '"8a,   ,d88',
      ' `"8bbdP"Y8',
    ],
    o: [
      '', '', '',
      ' ,adPPYba, ',
      'a8"     "8a',
      '8b       d8',
      '"8a,   ,a8"',
      ' `"YbbdP"\' ',
    ],
    z: [
      '', '', '',
      '888888888',
      '     a8P"',
      '  ,d8P\'  ',
      ',d8"     ',
      '888888888',
    ],
    r: [
      '', '', '',
      '8b,dPPYba,',
      '88P\'   "Y8',
      '88        ',
      '88        ',
      '88        ',
    ],
  };
  const WORD_ROWS = (() => {
    const out = [];
    for (let r = 0; r < 8; r++) {
      out.push(WORD.split('').map((l) => {
        const g = GLYPHS[l];
        const w = Math.max(...g.map((x) => x.length));
        return g[r].padEnd(w, ' ');
      }).join(' '));
    }
    return out;
  })();
  const WORD_COLS = WORD_ROWS[0].length;

  // ---------- состояние ----------
  let W = 0, H = 0, dpr = 1;
  let cols = 0, rows = 0, n = 0, cw = 0, ch = 0, cwD = 0, chD = 0, offX = 0;
  let S = 1, cx = 0, cy = 0;
  let atlas = null, glyphIx = {}, ramp = [], edgeIx = [], scramble = [];
  let B, HOTM, DIRC, DITH, HSH, WREV, WCH, exCol, yUc, yLc, sUc, sLc, shUc, shLc, yCc;
  let glowImg = null;

  const gaze = { x: 0, y: 0.2, tx: 0, ty: 0.2 };
  const ptr = { x: 0, y: 0, active: false, last: -1e9 };
  let pupil = 0.56;
  let open = 0;
  let blinkAt = 4.2, blinkT = -1, blinkDouble = false;
  let wanderAt = 0, microAt = 0, mx = 0, my = 0;
  let t0 = 0, last = 0, running = false, visible = true, readyDone = false;

  // ---------- атлас символов ----------
  function buildAtlas() {
    const set = Array.from(new Set((CANDIDATES + EDGE + WORD_ROWS.join('').replace(/ /g, '') + '0123456789').split('')));
    const fs = cwD / 0.6;
    const c = document.createElement('canvas');
    c.width = set.length * cwD;
    c.height = chD * 2;
    const a = c.getContext('2d', { willReadFrequently: true });
    a.font = `700 ${fs}px ${FONT}`;
    a.textAlign = 'center';
    a.textBaseline = 'alphabetic';
    const base = chD / 2 + fs * 0.365;
    glyphIx = {};
    for (let row = 0; row < 2; row++) {
      a.fillStyle = row ? HOT : RED;
      set.forEach((g, i) => {
        glyphIx[g] = i;
        a.save();
        a.beginPath();
        a.rect(i * cwD, row * chD, cwD, chD);
        a.clip();
        a.fillText(g, i * cwD + cwD / 2, row * chD + base);
        a.restore();
      });
    }
    // реальная плотность каждого кандидата в этом шрифте
    const data = a.getImageData(0, 0, c.width, chD).data;
    const dens = CANDIDATES.split('').map((g) => {
      const i = glyphIx[g];
      let sum = 0;
      for (let y = 0; y < chD; y++) {
        for (let x = 0; x < cwD; x++) sum += data[(y * c.width + i * cwD + x) * 4 + 3];
      }
      return { g, d: sum };
    }).sort((p, q) => p.d - q.d);
    const lo = dens[0].d, hi = dens[dens.length - 1].d;
    ramp = [];
    for (let k = 1; k <= LEVELS; k++) {
      const target = lo + (hi - lo) * Math.pow((k - 1) / (LEVELS - 1), 0.9);
      let best = dens[0];
      for (const d of dens) if (Math.abs(d.d - target) < Math.abs(best.d - target)) best = d;
      const ix = glyphIx[best.g];
      if (ramp[ramp.length - 1] !== ix) ramp.push(ix);
    }
    edgeIx = EDGE.split('').map((g) => glyphIx[g]);
    scramble = (CANDIDATES.slice(4) + '0123456789').split('').map((g) => glyphIx[g]);
    atlas = c;
  }

  // ---------- сетка и раскладка ----------
  function build() {
    const r = hero.getBoundingClientRect();
    W = r.width;
    H = r.height;
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    const cwCss = clamp(W / 178, 4.5, 9);
    cwD = Math.max(4, Math.round(cwCss * dpr));
    chD = Math.round(cwD * 1.92);
    cw = cwD / dpr;
    ch = chD / dpr;
    cols = Math.ceil(W / cw) + 1;
    rows = Math.ceil(H / ch) + 1;
    n = cols * rows;
    offX = -(cols * cw - W) / 2;

    for (const c of [cv, glowCv]) {
      c.style.width = cols * cw + 'px';
      c.style.height = rows * ch + 'px';
      c.style.left = offX + 'px';
    }
    cv.width = cols * cwD;
    cv.height = rows * chD;
    glowCv.width = cols;
    glowCv.height = rows;
    glowImg = gctx.createImageData(cols, rows);
    ctx.imageSmoothingEnabled = false;

    buildAtlas();

    B = new Float32Array(n);
    HOTM = new Uint8Array(n);
    DIRC = new Int8Array(n);
    DITH = new Float32Array(n);
    HSH = new Float32Array(n);
    WREV = new Float32Array(n);
    WCH = new Int16Array(n).fill(-1);
    exCol = new Float32Array(cols);
    yUc = new Float32Array(cols);
    yLc = new Float32Array(cols);
    sUc = new Float32Array(cols);
    sLc = new Float32Array(cols);
    shUc = new Float32Array(cols);
    shLc = new Float32Array(cols);
    yCc = new Float32Array(cols);

    for (let rr = 0; rr < rows; rr++) {
      for (let c = 0; c < cols; c++) {
        const i = rr * cols + c;
        const v = 52.9829189 * ((0.06711056 * c + 0.00583715 * rr) % 1);
        DITH[i] = v - Math.floor(v);
        HSH[i] = hash3(c, rr, 17);
      }
    }

    // раскладка: текст внизу, над ним надпись, всё остальное занимает глаз
    const portrait = W / H < 0.8;
    const copyTop = copy.offsetTop;
    const topPad = portrait ? 54 : 26;
    const wmW = WORD_COLS * cw;
    const wmH = WORD_ROWS.length * ch;
    const wmTop = copyTop - clamp(H * 0.032, 14, 34) - wmH;
    const eyeAvail = Math.max(120, wmTop - topPad);
    S = Math.min(portrait ? W * 0.88 : W * 0.47, eyeAvail / 0.8);
    cx = W / 2;
    cy = topPad + eyeAvail * 0.5 + S * 0.04;

    for (let c = 0; c < cols; c++) exCol[c] = ((c + 0.5) * cw + offX - cx) / S;

    // надпись dozor встаёт в ту же сетку
    const wc0 = Math.round((cx - wmW / 2 - offX) / cw);
    const wr0 = Math.round(wmTop / ch);
    WORD_ROWS.forEach((line, rr) => {
      for (let k = 0; k < line.length; k++) {
        const g = line[k];
        const c = wc0 + k, r2 = wr0 + rr;
        if (g === ' ' || c < 0 || c >= cols || r2 < 0 || r2 >= rows) continue;
        const i = r2 * cols + c;
        WCH[i] = glyphIx[g];
        WREV[i] = k / line.length;
      }
    });
  }

  // ---------- движение ----------
  function updateState(t, dt, T) {
    // куда смотреть
    const intro = T < 3.0;
    if (intro) {
      if (T < 1.55) { gaze.tx = 0; gaze.ty = 0.22; }
      else if (T < 2.0) { gaze.tx = -0.78; gaze.ty = 0.02; }
      else if (T < 2.5) { gaze.tx = 0.78; gaze.ty = -0.02; }
      else { gaze.tx = 0; gaze.ty = 0; }
    } else if (ptr.active && t - ptr.last < 3.5) {
      const dx = (ptr.x - cx) / (W * 0.42);
      const dy = (ptr.y - cy) / (H * 0.42);
      gaze.tx = clamp((dx / (1 + Math.abs(dx) * 0.55)) * 1.25, -1, 1);
      gaze.ty = clamp((dy / (1 + Math.abs(dy) * 0.55)) * 1.25, -1, 1);
    } else if (t > wanderAt) {
      // сам осматривается: чаще смотрит прямо, иногда в сторону
      if (Math.random() < 0.45) { gaze.tx = 0; gaze.ty = 0; }
      else {
        gaze.tx = (Math.random() * 2 - 1) * 0.85;
        gaze.ty = (Math.random() * 2 - 1) * 0.45;
      }
      wanderAt = t + 0.9 + Math.random() * 2.4;
    }
    if (t > microAt) {
      mx = (Math.random() - 0.5) * 0.03;
      my = (Math.random() - 0.5) * 0.03;
      microAt = t + 0.25 + Math.random() * 0.9;
    }
    const k = 1 - Math.exp(-dt * 13);
    gaze.x += (gaze.tx + mx - gaze.x) * k;
    gaze.y += (gaze.ty + my - gaze.y) * k;

    // веко: открытие в начале, потом моргания
    let o;
    if (T < 0.6) o = 0;
    else if (T < 1.75) {
      const p = (T - 0.6) / 1.15;
      o = 1 - Math.pow(1 - p, 4);
      o += Math.sin(p * Math.PI) * 0.035;
    } else o = 1;
    if (T > 3.2) {
      if (blinkT < 0 && t > blinkAt) { blinkT = 0; blinkDouble = Math.random() < 0.18; }
      if (blinkT >= 0) {
        blinkT += dt;
        const c = 0.075, hold = 0.035, op = 0.19;
        if (blinkT < c) o = 1 - sq(blinkT / c);
        else if (blinkT < c + hold) o = 0;
        else if (blinkT < c + hold + op) { const p = (blinkT - c - hold) / op; o = 1 - Math.pow(1 - p, 2.4); }
        else {
          blinkT = -1;
          if (blinkDouble) { blinkAt = t + 0.12; blinkDouble = false; }
          else blinkAt = t + 2.8 + Math.random() * 5.5;
        }
      }
    }
    open = o;

    // зрачок: сужается на свету (при открытии) и когда курсор близко
    let pt = 0.31 + 0.022 * Math.sin(t * 0.9) + 0.012 * Math.sin(t * 2.3 + 1);
    if (T < 0.9) pt = 0.58;
    if (ptr.active && t - ptr.last < 3.5 && !intro) {
      const d = Math.hypot(ptr.x - cx, ptr.y - cy) / S;
      pt -= 0.09 * (1 - smooth(0.1, 0.9, d));
    }
    pupil += (pt - pupil) * (1 - Math.exp(-dt * 3.2));
  }

  // ---------- поле яркости ----------
  function field(t, T) {
    const yaw = gaze.x * 0.56, pitch = gaze.y * 0.3;
    const gx = Math.sin(yaw) * Math.cos(pitch), gy = Math.sin(pitch), gz = Math.cos(yaw) * Math.cos(pitch);
    const rl = Math.hypot(gz, gx) || 1;
    const rx = gz / rl, rz = -gx / rl;
    const ux = gy * rz, uy = gz * rx - gx * rz, uz = -gy * rx;
    const k = 1 - open;
    const down = Math.max(0, gaze.y), up = Math.max(0, -gaze.y);
    const lineP = T < 0.6 ? smooth(0, 0.55, T) * 1.06 : 2;

    for (let c = 0; c < cols; c++) {
      const x = exCol[c];
      const su = upShape(x), sl = loShape(x);
      const yuo = lidBase(x) - AU * su * (1 - 0.3 * down + 0.07 * up);
      const ylo = lidBase(x) + AL * sl * (1 + 0.1 * down - 0.12 * up);
      yUc[c] = yuo + (ylo - yuo) * k * 0.93;
      yLc[c] = ylo - (ylo - yuo) * k * 0.07;
      shUc[c] = su;
      shLc[c] = sl;
      const arc = Math.max(0, 1 - x * x);
      yCc[c] = yuo - (0.078 * Math.sqrt(arc) + 0.014) + k * 0.07;
    }
    const dxc = cw / S;
    for (let c = 0; c < cols; c++) {
      const a = Math.max(0, c - 1), b = Math.min(cols - 1, c + 1);
      sUc[c] = (yUc[b] - yUc[a]) / ((b - a) * dxc);
      sLc[c] = (yLc[b] - yLc[a]) / ((b - a) * dxc);
    }

    // блик: отражение окна сверху слева
    const icx = RE * gx, icy = EY0 + RE * gy;
    const s1x = icx * 0.6 - 0.105, s1y = icy * 0.6 - 0.112;
    const rp = pupil;
    const yMin = -0.78, yMax = 0.6;

    for (let r = 0; r < rows; r++) {
      const y = ((r + 0.5) * ch - cy) / S;
      const row = r * cols;
      if (y < yMin || y > yMax) {
        for (let c = 0; c < cols; c++) { B[row + c] = 0; HOTM[row + c] = 0; DIRC[row + c] = -1; }
        continue;
      }
      for (let c = 0; c < cols; c++) {
        const i = row + c;
        const x = exCol[c];
        let b = 0, hot = 0, dir = -1;
        if (x <= -1.25 || x >= 1.25 || Math.abs(x) > lineP) { B[i] = 0; HOTM[i] = 0; DIRC[i] = -1; continue; }

        if (x > -1 && x < 1) {
          const yu = yUc[c], yl = yLc[c];
          if (y > yu && y < yl) {
            const yy = y - EY0;
            const rr = x * x + yy * yy;
            if (rr < RE2) {
              const z = Math.sqrt(RE2 - rr);
              const sph = z / RE;
              const cosd = (x * gx + yy * gy + z * gz) / RE;
              if (cosd > COS_A) {
                // радужка
                const rho = Math.acos(cosd > 1 ? 1 : cosd) / IRIS_A;
                const pr = x * rx + z * rz;
                const pu = x * ux + yy * uy + z * uz;
                const len = Math.hypot(pr, pu) || 1;
                const ct = pr / len, st = pu / len;
                const f1 = n3(ct * 5.5 + 11, st * 5.5 + 7, rho * 1.1 + t * 0.05);
                const f2 = n3(ct * 15 + 3, st * 15 + 5, rho * 2.2 - t * 0.08);
                const f3 = n3(ct * 34, st * 34, rho * 3.6 + t * 0.04);
                let fib = 0.38 * f1 + 0.37 * f2 + 0.25 * f3;
                fib = smooth(0.3, 0.72, fib);
                // ярче всего у зрачка, к краю радужка гаснет, волокна дают лучи
                const fall = Math.exp(-(rho - rp) / 0.62);
                b = fall * (0.24 + 0.95 * fib);
                b *= 1 - 0.45 * smooth(0.76, 0.92, rho);
                // штрихи радужки идут по радиусу, границы секторов размыты
                const ang = Math.atan2(y - icy, x - icx) + (DITH[i] - 0.5) * 0.55;
                dir = DIRMAP[((Math.round(ang / (Math.PI / 4)) % 4) + 4) % 4];
                // ободок радужки и край зрачка плотные и круглые
                const rim = Math.exp(-sq((rho - 0.95) / 0.04)) * (0.72 + 0.25 * fib);
                const pring = Math.exp(-sq((rho - (rp + 0.05)) / 0.038)) * 0.95;
                if (rim > b) { b = rim; if (rim > 0.45) dir = -1; }
                if (pring > b) { b = pring; if (pring > 0.45) dir = -1; }
                b *= smooth(rp - 0.02, rp + 0.035, rho);
              } else {
                // склера
                b = 0.016 + 0.06 * Math.pow(sph, 2.2);
                b *= 0.55 + 0.9 * n3(x * 7 + 40, y * 7, 3.3);
              }
            } else b = 0.01;
            // тень от век
            b *= 0.45 + 0.55 * smooth(0, 0.1, y - yu);
            b *= 0.6 + 0.4 * smooth(0, 0.05, yl - y);
            // блики
            const d1 = sq((x - s1x) / 0.064) + sq((y - s1y) / 0.05);
            if (d1 < 2.2) {
              const sp = Math.exp(-d1 * d1 * 0.9) * 1.25;
              if (sp > b) { b = sp; dir = -1; if (sp > 0.6) hot = 1; }
            }
          } else {
            // свечение вокруг глаза и объём верхнего века
            const da = y < yu ? yu - y : y - yl;
            const arc = Math.max(0, 1 - x * x);
            const smoke = 0.3 + 1.4 * n3(x * 2.6 + t * 0.04, y * 2.6, t * 0.06);
            b = (y < yu ? 0.075 * Math.exp(-da / 0.11) : 0.04 * Math.exp(-da / 0.07)) * smoke * (0.25 + 0.75 * arc);
            // складка над веком
            const dc = y - yCc[c];
            const lc = Math.exp(-sq(dc / 0.01)) * 0.3 * Math.pow(Math.max(0, 1 - x * x), 0.8) * (1 - 0.9 * k);
            if (lc > b) b = lc;
          }
          // линии век
          const su = shUc[c], sl = shLc[c];
          const du = (y - yu) / Math.sqrt(1 + sq(sUc[c]));
          const lu = Math.exp(-sq(du / (0.011 + 0.013 * su))) * (0.5 + 0.5 * su);
          if (lu > b) b = lu;
          const dl = (y - yl) / Math.sqrt(1 + sq(sLc[c]));
          const ll = Math.exp(-sq(dl / (0.008 + 0.006 * sl))) * (0.3 + 0.34 * sl + 0.3 * k);
          if (ll > b) b = ll;
        } else {
          const ex = x < 0 ? -1 : 1;
          const d = Math.hypot(x - ex, y - lidBase(ex));
          b = 0.03 * Math.exp(-d / 0.07) * (0.3 + 1.4 * n3(x * 2.6 + t * 0.04, y * 2.6, t * 0.06));
        }
        B[i] = b > 1 ? 1 : b;
        HOTM[i] = hot;
        DIRC[i] = dir;
      }
    }
  }

  // ---------- отрисовка ----------
  function draw(t, T) {
    field(t, T);

    ctx.clearRect(0, 0, cv.width, cv.height);
    const gd = glowImg.data;
    const top = ramp.length - 1;
    const reveal = T < 2 ? smooth(0.45, 1.85, T) : 1;
    const staticAmp = T < 1.9 ? 1 - smooth(0.25, 1.9, T) : 0;
    const wr = (T - 1.3) / 0.95;
    const fq = Math.floor(t * 14);
    const sn = scramble.length;

    for (let i = 0; i < n; i++) {
      let b = B[i];
      let gi = -1, alpha = 0, row = 0, glow = 0;

      if (b > 0.012) {
        const r = (i / cols) | 0, c = i - r * cols;
        if (HSH[i] > reveal) {
          // ещё не проявилось: случайный символ
          if (b > 0.05) {
            gi = scramble[(hash3(c, r, fq) * sn) | 0];
            alpha = 0.18 + 0.5 * b;
            glow = b * 0.5;
          }
        } else {
          const d = DIRC[i];
          if (d >= 0 && b > 0.1 && b < 0.5) {
            gi = edgeIx[d];
            alpha = clamp(0.38 + b * 1.5, 0, 1);
          } else {
            const L = b * (top + 1) - 1;
            const li = Math.min(top, Math.floor(L + (L < 1.5 ? DITH[i] : 0.5 + (DITH[i] - 0.5) * 0.45)));
            if (li >= 0) { gi = ramp[li]; alpha = clamp(0.3 + b * 0.9, 0, 1); }
          }
          row = HOTM[i];
          glow = b;
        }
      }

      // надпись dozor
      if (WCH[i] >= 0 && wr > 0) {
        const lead = WREV[i] * 0.8 + HSH[i] * 0.2;
        if (lead < wr) { gi = WCH[i]; alpha = 1; row = 0; glow = 0.42; }
        else if (lead < wr + 0.18) {
          const r = (i / cols) | 0, c = i - r * cols;
          gi = scramble[(hash3(c, r, fq) * sn) | 0];
          alpha = 0.5; row = 0; glow = 0.15;
        }
      }

      // помехи в самом начале
      if (gi < 0 && staticAmp > 0) {
        const r = (i / cols) | 0, c = i - r * cols;
        if (hash3(c, r, fq + 91) < 0.03 * staticAmp) {
          gi = ramp[(hash3(c, r, fq + 7) * 4) | 0];
          alpha = 0.3 * staticAmp;
        }
      }

      const o = i * 4;
      gd[o] = 255; gd[o + 1] = 42; gd[o + 2] = 26;
      gd[o + 3] = glow > 0 ? Math.min(255, Math.pow(glow, 1.35) * (DIRC[i] >= 0 ? 330 : 255)) : 0;

      if (gi >= 0 && alpha > 0.02) {
        const r = (i / cols) | 0, c = i - r * cols;
        ctx.globalAlpha = alpha;
        ctx.drawImage(atlas, gi * cwD, row * chD, cwD, chD, c * cwD, r * chD, cwD, chD);
      }
    }
    ctx.globalAlpha = 1;
    gctx.putImageData(glowImg, 0, 0);
  }

  // ---------- цикл ----------
  function tick(now) {
    if (!running) return;
    requestAnimationFrame(tick);
    if (!visible) { last = now; return; }
    const t = now / 1000;
    const dt = Math.min(0.05, (now - last) / 1000);
    last = now;
    const T = (now - t0) / 1000;
    updateState(t, dt, T);
    draw(t, T);
    if (!readyDone && T > 2.05) { readyDone = true; hero.classList.add('ready'); }
  }

  function still() {
    gaze.x = gaze.tx = 0; gaze.y = gaze.ty = 0;
    open = 1; pupil = 0.31;
    draw(12.3, 99);
    hero.classList.add('ready');
  }

  function start() {
    build();
    if (reduce) { still(); return; }
    t0 = last = performance.now();
    blinkAt = t0 / 1000 + 4.4;
    running = true;
    requestAnimationFrame(tick);
  }

  let rz = 0;
  window.addEventListener('resize', () => {
    clearTimeout(rz);
    rz = setTimeout(() => { build(); if (reduce) still(); }, 80);
  });

  window.addEventListener('pointermove', (e) => {
    const r = hero.getBoundingClientRect();
    ptr.x = e.clientX - r.left;
    ptr.y = e.clientY - r.top;
    ptr.active = true;
    ptr.last = performance.now() / 1000;
  }, { passive: true });

  window.addEventListener('pointerdown', (e) => {
    const r = hero.getBoundingClientRect();
    ptr.x = e.clientX - r.left;
    ptr.y = e.clientY - r.top;
    ptr.active = true;
    ptr.last = performance.now() / 1000;
    // на нажатие рядом с глазом он моргает
    if (blinkT < 0 && Math.hypot(ptr.x - cx, ptr.y - cy) < S * 0.6) blinkAt = 0;
  }, { passive: true });

  document.addEventListener('visibilitychange', () => { visible = !document.hidden; });
  if ('IntersectionObserver' in window) {
    new IntersectionObserver((es) => { visible = es[0].isIntersecting && !document.hidden; }).observe(hero);
  }

  const fontReady = document.fonts && document.fonts.load
    ? Promise.race([
        document.fonts.load('700 16px "JetBrains Mono"', '@#dozor'),
        new Promise((res) => setTimeout(res, 1400)),
      ]).catch(() => {})
    : Promise.resolve();
  fontReady.then(start);
  // если шрифт доехал позже, пересобрать атлас
  if (document.fonts && document.fonts.ready) {
    document.fonts.ready.then(() => { if (cols) { buildAtlas(); if (reduce) still(); } });
  }
})();
