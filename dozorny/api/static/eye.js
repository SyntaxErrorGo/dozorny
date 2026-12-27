/*
 * dozor: глаз из символов.
 * Глаз не картинка. Каждый кадр считается поле яркости (веки, склера, радужка,
 * зрачок, блик), потом каждая ячейка сетки превращается в символ нужной плотности.
 * Фоном падают строки логов и метрик. Иногда глаз находит среди них ошибку,
 * переводит на неё взгляд, и под ней печатается вывод из настоящего отчёта.
 * Зависимостей нет. Первая версия без фона лежит в v1/, варианты глаза в eyes.html.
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
  const WORD = 'dozorny'; // на лендинге dozor, в самом сервисе полное имя
  const LEVELS = 10;

  // варианты глаза: ?eye=base|round|veins|lens|radar|rhomb, радужка отдельно: ?iris=fibers|neural
  // ещё переключатели: ?pupil=round|slit, ?lashes=1, ?logs=0, ?bare=1 (без текста, для галереи)
  const Q = new URLSearchParams(location.search);
  const EYES = {
    base: { lids: 'sharp', pupil: 'slit', iris: 'fibers' },
    round: { lids: 'sharp', pupil: 'round', iris: 'fibers' },
    veins: { lids: 'sharp', pupil: 'slit', iris: 'fibers', veins: true },
    lens: { lids: 'soft', pupil: 'round', iris: 'aperture' },
    radar: { lids: 'ring', pupil: 'round', iris: 'radar' },
    rhomb: { lids: 'rhomb', pupil: 'slit', iris: 'fibers' },
  };
  const V = Object.assign({}, EYES[Q.get('eye')] || EYES.base);
  if (Q.get('pupil')) V.pupil = Q.get('pupil');
  if (Q.get('iris')) V.iris = Q.get('iris'); // fibers | neural | rings | aperture | radar
  const SLIT = V.pupil === 'slit';
  const RING = V.lids === 'ring';
  const CREASE = V.lids === 'sharp' || V.lids === 'soft';
  const LASHES = Q.get('lashes') === '1' && V.lids === 'sharp';
  const LOGS = Q.get('logs') !== '0';
  const BARE = Q.get('bare') === '1';
  // вспышка радужки, гребень и третье веко выключены, включаются для сравнения: ?flare=1, ?brow=1, ?mem=1
  const BROW = V.lids === 'sharp' && Q.get('brow') === '1';
  const MEM = V.lids === 'sharp' && Q.get('mem') === '1';
  const FLARE = Q.get('flare') === '1';
  const NERVE = Q.get('nerve') === '1'; // линия от глаза к ошибке, выключена
  // волна по логам и три зрачка включены, выключаются для сравнения: ?wave=0, ?split=0
  const WAVE = Q.get('wave') !== '0';   // от глаза к ошибке расходится волна, логи под ней вспыхивают
  const SPLIT = Q.get('split') !== '0'; // при взгляде на ошибку зрачок делится на три щели
  if (BARE) document.documentElement.classList.add('bare');
  const PB = SLIT ? 0.3 : 0.24; // обычный размер зрачка
  const SPEC = Q.get('spec') === '1'; // светлый блик на глазу, выключен. Вернуть: ?spec=1
  const TAU = Math.PI * 2;

  // геометрия глаза, в долях полуширины глаза
  const LID = {
    sharp: { au: 0.355, al: 0.285, ri: 0.33 },
    soft: { au: 0.355, al: 0.325, ri: 0.35 },
    rhomb: { au: 0.38, al: 0.38, ri: 0.3 },
    ring: { au: 0, al: 0, ri: 0.4 },
  }[V.lids];
  const AU = LID.au;         // высота верхнего века
  const AL = LID.al;         // глубина нижнего века
  const RO = 0.47;           // радиус круглой оправы у варианта без век
  const RE = 0.92;           // радиус глазного яблока
  const RE2 = RE * RE;
  const EY0 = V.lids === 'sharp' || V.lids === 'soft' ? -0.02 : 0; // центр яблока по вертикали
  const RI = LID.ri;         // видимый радиус радужки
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

  // ---------- нейросеть в радужке ----------
  // Узлы стоят слоями от края к зрачку, между слоями связи. Всё считается один раз
  // в таблицу NT x NT: для каждой точки радужки ближайшая связь, расстояние до неё и до узла.
  const NT = 128;
  const SEGS = [];
  const netSeg = new Int16Array(NT * NT).fill(-1);
  const netDist = new Float32Array(NT * NT).fill(9);
  const netU = new Float32Array(NT * NT);
  const netNode = new Float32Array(NT * NT).fill(9);
  (function buildNet() {
    const layers = [[0.42, 6, 0.25], [0.74, 11, 0.1]];
    const nodes = layers.map(([r, n, off], li) => {
      const out = [];
      for (let i = 0; i < n; i++) {
        const a = ((i + off + (hash3(li, i, 41) - 0.5) * 0.3) / n) * TAU;
        out.push([r * Math.cos(a), r * Math.sin(a), a]);
      }
      return out;
    });
    const add = (a, b) => {
      const dx = b[0] - a[0], dy = b[1] - a[1];
      const ax = Math.abs(dx), ay = Math.abs(dy);
      const i = SEGS.length;
      SEGS.push({
        ax: a[0], ay: a[1], dx, dy, len: Math.hypot(dx, dy),
        ph: hash3(i, 7, 43), sp: 0.3 + 0.45 * hash3(i, 9, 43),
        dir: ax > ay * 2.41 ? 0 : ay > ax * 2.41 ? 1 : (dx > 0) === (dy > 0) ? 3 : 2,
      });
    };
    const LAST = nodes.length - 1;
    for (const nd of nodes[LAST]) add([0.95 * Math.cos(nd[2]), 0.95 * Math.sin(nd[2])], nd);
    for (let li = LAST; li >= 1; li--) {
      nodes[li].forEach((o, i) => {
        const near = nodes[li - 1].slice().sort((p, q) => Math.hypot(p[0] - o[0], p[1] - o[1]) - Math.hypot(q[0] - o[0], q[1] - o[1]));
        add(o, near[0]);
        if (hash3(li, i, 47) > 0.45) add(o, near[1]);
      });
    }
    for (const nd of nodes[0]) add(nd, [0.12 * Math.cos(nd[2]), 0.12 * Math.sin(nd[2])]);
    const all = nodes.flat();
    for (let j = 0; j < NT; j++) {
      const ly = ((j + 0.5) / NT) * 2 - 1;
      for (let i = 0; i < NT; i++) {
        const lx = ((i + 0.5) / NT) * 2 - 1;
        if (lx * lx + ly * ly > 1.08) continue;
        const ti = j * NT + i;
        for (let k = 0; k < SEGS.length; k++) {
          const g = SEGS[k];
          const u = clamp(((lx - g.ax) * g.dx + (ly - g.ay) * g.dy) / (g.len * g.len), 0, 1);
          const d = Math.hypot(lx - g.ax - g.dx * u, ly - g.ay - g.dy * u);
          if (d < netDist[ti]) { netDist[ti] = d; netSeg[ti] = k; netU[ti] = u; }
        }
        for (const nd of all) {
          const d = Math.hypot(lx - nd[0], ly - nd[1]);
          if (d < netNode[ti]) netNode[ti] = d;
        }
      }
    }
  })();

  // форма век. sharp: внешний угол задран, внутренний загнут вниз, верхнее веко нависает.
  // soft: обычный миндаль. rhomb: прямые линии, ромб.
  const upShape = V.lids === 'sharp'
    ? (x) => {
        const xs = x - 0.2 * (1 - x * x);
        const a = 1 - Math.pow(Math.abs(xs), 1.7);
        return a > 0 ? Math.pow(a, 0.82) : 0;
      }
    : V.lids === 'soft'
    ? (x) => {
        const xs = x + 0.07 * (1 - x * x);
        const a = 1 - Math.pow(Math.abs(xs), 2.3);
        return a > 0 ? Math.pow(a, 0.72) : 0;
      }
    : (x) => Math.max(0, 1 - Math.abs(x));
  const loShape = V.lids === 'sharp'
    ? (x) => {
        const xs = x + 0.06 * (1 - x * x);
        const a = 1 - Math.pow(Math.abs(xs), 2.2);
        return a > 0 ? Math.pow(a, 1.15) : 0;
      }
    : V.lids === 'soft'
    ? (x) => {
        const xs = x - 0.1 * (1 - x * x);
        const a = 1 - Math.pow(Math.abs(xs), 2.0);
        return a > 0 ? Math.pow(a, 0.85) : 0;
      }
    : (x) => Math.max(0, 1 - Math.abs(x));
  const lidBase = V.lids === 'sharp'
    ? (x) => -0.075 * x + 0.07 * sq(smooth(-0.6, -1, x))
    : V.lids === 'soft'
    ? (x) => -0.045 * x
    : () => 0;

  // ---------- строки фона ----------
  // Фон иллюстративный: так выглядят логи и метрики, которые попадают к dozor.
  // Со стенда взят только текст ошибки сервиса shop (reports/).
  // Остальные ошибки и все ответы dozor написаны как примеры, это не его настоящий вывод.
  // Сам чинить dozor пока не умеет: зачёркнутые ошибки показывают, каким он задуман.
  const pad2 = (v) => String(v).padStart(2, '0');
  function stamp(s, k) {
    const sec = Math.floor((((52680 - k * 0.43 + s * 0.11) % 86400) + 86400) % 86400);
    return `${pad2(Math.floor(sec / 3600))}:${pad2(Math.floor(sec / 60) % 60)}:${pad2(sec % 60)}`;
  }
  const hx = (s, k, n) => Math.floor(hash3(s, k, 31) * 16 ** n).toString(16).padStart(n, '0');
  const num = (s, k, z, a, b) => a + Math.floor(hash3(s, k, z) * (b - a));
  const SVC = ['checkout', 'payments', 'orders', 'catalog', 'auth', 'billing'];
  const svc = (s, k) => SVC[num(s, k, 33, 0, SVC.length)];
  const pod = (s, k) => `${svc(s, k)}-${hx(s, k, 9)}-${hx(s, k + 7, 5)}`;

  // ошибки: источник, текст, ответ dozor, признак, что он чинит это сам (тогда ошибка зачёркивается),
  // и что он в итоге сделал: этим заканчивается фраза под надписью
  const ERRS = [
    ['shop', (s, k) => `order ${num(s, k, 9, 100000, 999999)} failed: OperationalError: failed to resolve host 'db': [Errno -2] Name or service not known`,
      'Сервис не видит базу: имя db пропало из сети. Поднимаю контейнер базы обратно', 1, 'поднял базу'],
    ['kubelet', (s, k) => `Back-off restarting failed container app in pod ${pod(s, k)}`,
      'Под падает сразу после старта: в новом выкате сломан конфиг. Откатываю на прошлую ревизию', 1, 'откатил выкат'],
    ['kernel', (s, k) => `Memory cgroup out of memory: Killed process ${num(s, k, 9, 2000, 60000)} (java) total-vm:${num(s, k, 8, 2, 9)}190236kB`,
      'Ядро убило контейнер по памяти. Рост ровный, это утечка. Снял дамп памяти, передаю разработчикам', 0, 'снял дамп памяти'],
    ['sched', () => '0/6 nodes are available: 2 Insufficient cpu, 4 Insufficient memory. preemption: 0/6 nodes are available',
      'Поду негде встать: узлы забиты запросами. Добавляю узел в группу', 1, 'добавил узел'],
    ['kubelet', (s, k) => `Readiness probe failed: HTTP probe failed with statuscode: 503 pod=${pod(s, k)}`,
      'Сервис жив, но не готов: его база отвечает с таймаутами. Проблема в ней, иду туда', 0, 'нашёл виновника'],
    ['kubelet', (s, k) => `Failed to pull image "registry.local/shop/${svc(s, k)}:1.${num(s, k, 9, 20, 60)}.0": rpc error: code = NotFound desc = manifest unknown`,
      'Такого тега нет в реестре: сборка не доехала до публикации. Возвращаю выкат на прошлый тег', 1, 'откатил образ'],
    ['kube-ctl', (s, k) => `Node worker-${num(s, k, 9, 1, 7)} status is now: NodeNotReady`,
      'Узел замолчал: все его метрики пропали разом. Вывожу узел из работы, поды переезжают', 1, 'вывел узел из работы'],
    ['kubelet', (s, k) => `Evicted pod ${pod(s, k)}: The node was low on resource: ephemeral-storage`,
      'На узле кончается диск: его съели логи контейнеров. Чищу старые логи', 1, 'почистил диск'],
    ['kubelet', (s, k) => `Liveness probe failed: Get "http://10.42.${num(s, k, 8, 0, 9)}.${num(s, k, 9, 2, 250)}:8080/healthz": context deadline exceeded`,
      'Сервис завис, в логах перед этим тишина. Снимаю дамп потоков, пока его не перезапустили', 0, 'снял дамп потоков'],
    ['mimir', () => 'level=error component=distributor msg="push refused" err="per-user series limit of 150000 exceeded (err-mimir-max-series-per-user)"',
      'Тенант упёрся в лимит серий: размножилась метка user_id. Отбрасываю её на входе', 1, 'срезал метку'],
    ['mimir', () => 'level=warn component=ingester msg="sample out of order" err="err-mimir-sample-out-of-order" series={__name__="http_requests_total"}',
      'Метрики приходят из прошлого: одну серию пишут два источника сразу. Отключаю дубль', 1, 'отключил дубль'],
    ['mimir', () => 'level=error component=querier msg="query failed" err="too many unhealthy instances in the ring"',
      'В кольце ингестеров слишком много нездоровых. Сам это не трогаю, бужу дежурного', 0, 'собрал сводку'],
    ['mimir', () => 'level=error component=compactor msg="failed to compact user blocks" user=prod err="context deadline exceeded"',
      'Компактор не успевает сжимать блоки, хранилище растёт. Добавляю ему реплику', 1, 'добавил реплику'],
    ['grafana', () => 'logger=context level=error msg="Request Completed" method=POST path=/api/ds/query status=500 duration=30.001s',
      'Grafana ни при чём: она 30 секунд ждала источник данных. Виноват тяжёлый запрос, отправил его автору', 0, 'нашёл тяжёлый запрос'],
    ['grafana', (s, k) => `logger=ngalert.scheduler level=error msg="Failed to evaluate rule" rule_uid=${hx(s, k, 9)} err="context deadline exceeded"`,
      'Правило алерта не вычислилось. Этот алерт сейчас молчит не потому, что всё хорошо. Бужу дежурного', 0, 'проверил правило'],
    ['grafana', () => 'logger=sqlstore level=error msg="database is locked" retry=3',
      'Grafana упирается в блокировки SQLite. Лечится переездом на Postgres, завёл задачу', 0, 'завёл задачу'],
    ['postgres', () => 'FATAL:  sorry, too many clients already',
      'У базы кончились соединения: приложение не возвращает их в пул. Закрываю зависшие сессии', 1, 'закрыл сессии'],
    ['postgres', (s, k) => `ERROR:  deadlock detected DETAIL: Process ${num(s, k, 9, 3000, 9000)} waits for ShareLock on transaction ${num(s, k, 8, 80000, 99999)}; blocked by process ${num(s, k, 7, 3000, 9000)}`,
      'Две транзакции заперли друг друга, одну база уже отменила. Оба запроса передал разработчикам', 0, 'достал оба запроса'],
    ['postgres', () => 'ERROR:  canceling statement due to statement timeout STATEMENT: UPDATE orders SET status = $1 WHERE id = $2',
      'Запрос ждал блокировку от транзакции, забытой час назад. Завершаю её', 1, 'снял блокировку'],
    ['postgres', (s, k) => `PANIC:  could not write to file "pg_wal/xlogtemp.${num(s, k, 9, 100, 900)}": No space left on device`,
      'На диске базы кончилось место: WAL держит зависший слот репликации. Удаляю слот', 1, 'удалил слот'],
    ['postgres', () => 'FATAL:  the database system is in recovery mode',
      'База перезапустилась и восстанавливается. Ошибки пройдут сами, ищу, что её уронило', 0, 'ищет причину'],
    ['redis', () => "MISCONF Redis is configured to save RDB snapshots, but it's currently unable to persist to disk",
      'Redis не смог сохранить снимок: на диске нет места. Освобождаю место, запись вернётся', 1, 'освободил диск'],
    ['redis', () => "OOM command not allowed when used memory > 'maxmemory'",
      'Redis упёрся в maxmemory, а политика вытеснения не задана. Включаю allkeys-lru', 1, 'настроил Redis'],
    ['kafka', (s, k) => `ERROR [ReplicaManager broker=${num(s, k, 9, 1, 4)}] Error processing append on orders-${num(s, k, 8, 0, 12)}: NotEnoughReplicasException: ISR below min.insync.replicas`,
      'У партиции не осталось живых реплик: брокер отстал. Перезапускаю брокер', 1, 'поднял брокер'],
    ['kafka', () => 'WARN [Consumer groupId=billing] Offset commit failed: CommitFailedException: the group has already rebalanced',
      'Консьюмер слишком долго жуёт пачку и вылетает из группы. Уменьшаю ему размер пачки', 1, 'уменьшил пачку'],
    ['nginx', (s, k) => `upstream timed out (110: Connection timed out) while reading response header from upstream: "http://10.42.1.${num(s, k, 9, 2, 250)}:8000/order"`,
      'nginx ни при чём: бэкенд отвечает дольше его таймаута. Иду смотреть сервис за ним', 0, 'нашёл бэкенд'],
    ['nginx', () => 'no live upstreams while connecting to upstream, server: shop.local, request: "POST /order HTTP/1.1"',
      'nginx остался без бэкендов: все поды упали после выката. Откатываю выкат', 1, 'откатил выкат'],
    ['alertmgr', () => 'level=error component=dispatcher msg="Notify for alerts failed" num_alerts=3 err="telegram: Too Many Requests: retry after 31"',
      'Telegram режет уведомления по лимиту. Склеиваю алерты в одно сообщение', 1, 'склеил алерты'],
    ['opensrch', () => '[WARN ][o.o.c.r.a.DiskThresholdMonitor] high disk watermark [90%] exceeded on [node-1], shards will be relocated away',
      'Диск OpenSearch заполнен на 90%. Удаляю индексы старше 14 дней', 1, 'удалил индексы'],
    ['api', () => 'tls: failed to verify certificate: x509: certificate has expired or is not yet valid',
      'Истёк сертификат, запросы отбиваются ещё на TLS. Перевыпускаю сертификат', 1, 'продлил сертификат'],
    ['api', (s, k) => `dial tcp: lookup ${svc(s, k)}.prod.svc.cluster.local on 10.43.0.10:53: no such host`,
      'Имя сервиса не находится в DNS: в конфиге опечатка. Бужу автора выката', 0, 'нашёл опечатку'],
  ];
  // обычные строки: источник и текст
  const INFO = [
    ['shop', (s, k) => `order ${num(s, k, 9, 100000, 999999)} created in ${num(s, k, 8, 6, 48)} ms`],
    ['shop', (s, k) => `order ${num(s, k, 9, 100000, 999999)} created in ${num(s, k, 8, 6, 48)} ms`],
    ['nginx', (s, k) => `10.0.4.${num(s, k, 9, 2, 250)} "POST /order HTTP/1.1" 200 87 0.0${num(s, k, 8, 10, 99)}`],
    ['nginx', (s, k) => `10.0.4.${num(s, k, 9, 2, 250)} "GET /api/catalog?page=${num(s, k, 8, 1, 40)} HTTP/1.1" 200 5123 0.0${num(s, k, 7, 10, 99)}`],
    ['kubelet', (s, k) => `Started container app in pod ${pod(s, k)}`],
    ['kubelet', (s, k) => `Successfully pulled image "registry.local/shop/${svc(s, k)}:1.${num(s, k, 9, 20, 60)}.${num(s, k, 8, 0, 9)}" in 2.${num(s, k, 7, 1, 9)}s`],
    ['sched', (s, k) => `Successfully assigned prod/${pod(s, k)} to worker-${num(s, k, 9, 1, 7)}`],
    ['postgres', (s, k) => `LOG:  checkpoint complete: wrote ${num(s, k, 9, 20, 900)} buffers (${num(s, k, 8, 1, 9)}.${num(s, k, 7, 0, 9)}%)`],
    ['postgres', () => 'LOG:  connection authorized: user=shop database=shop'],
    ['mimir', (s, k) => `level=info component=ingester msg="TSDB head compaction completed" user=prod duration=1.${num(s, k, 9, 1, 9)}s`],
    ['grafana', (s, k) => `logger=context level=info msg="Request Completed" method=GET path=/api/dashboards/uid/shop status=200 duration=${num(s, k, 9, 4, 80)}ms`],
    ['kafka', (s, k) => `INFO [GroupCoordinator 1]: Stabilized group billing generation ${num(s, k, 9, 12, 90)}`],
    ['redis', () => 'Background saving terminated with success'],
    ['fluentbit', (s, k) => `[info] flush ${num(s, k, 9, 4, 90)} records to opensearch`],
    ['prom', (s, k) => `http_requests_total{job="shop",status="200"} ${num(s, k, 9, 9000, 90000)}`],
    ['prom', (s, k) => `http_requests_total{job="shop",status="503"} ${num(s, k, 9, 0, 40)}`],
    ['prom', (s, k) => `sum(rate(http_requests_total{job="shop"}[1m])) ${(4 + hash3(s, k, 9) * 1.2).toFixed(2)}`],
    ['prom', (s, k) => `histogram_quantile(0.95, ...{job="shop"}) ${(0.02 + hash3(s, k, 9) * 0.08).toFixed(5)}`],
    ['prom', (s, k) => `container_memory_working_set_bytes{pod="${pod(s, k)}"} ${num(s, k, 8, 120, 510)}Mi`],
    ['prom', () => 'up{job="shop"} 1'],
  ];
  const ERR_RATE = 0.13;
  const errIdx = (s, k) => num(s, k, 13, 0, ERRS.length);
  const fmt = (s, k, src, msg) => `${stamp(s, k)} ${src.padEnd(9, ' ')}${msg}`;
  const errText = (s, k) => { const e = ERRS[errIdx(s, k)]; return fmt(s, k, e[0], e[1](s, k)); };
  // подпись dozor: маленький глаз вместо слова
  const SIGN = '<o> ';
  const errVerdict = (s, k) => SIGN + ERRS[errIdx(s, k)][2];
  const errFixed = (s, k) => ERRS[errIdx(s, k)][3] === 1;
  function lineText(s, k) {
    if (hash3(s, k, 5) < 0.2) return null;
    if (hash3(s, k, 6) < ERR_RATE) return 'E';
    const e = INFO[num(s, k, 14, 0, INFO.length)];
    return fmt(s, k, e[0], e[1](s, k));
  }
  // перенос по словам на ширину колонки
  function wrap(text, w, indent) {
    const words = text.split(' ');
    const out = [];
    let cur = words[0];
    for (let i = 1; i < words.length; i++) {
      if (cur.length + 1 + words[i].length > w) { out.push(cur); cur = ' '.repeat(indent) + words[i]; }
      else cur += ' ' + words[i];
    }
    out.push(cur);
    return out;
  }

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
    ],    n: [
      '', '', '',
      '8b,dPPYba, ',
      '88P\'   `"8a',
      '88       88',
      '88       88',
      '88       88',
    ],
    y: [
      '', '', '',
      '8b       d8',
      '`8b     d8\'',
      ' `8b   d8\' ',
      '  `8b,d8\'  ',
      '    Y88\'   ',
      '    d8\'    ',
      '   d8\'     ',
    ],
  };
  function setWord(word) {
    const gl = word.split('').map((l) => GLYPHS[l]);
    const h = Math.max(...gl.map((g) => g.length));
    const out = [];
    for (let r = 0; r < h; r++) {
      out.push(gl.map((g) => (g[r] || '').padEnd(Math.max(...g.map((x) => x.length)), ' ')).join(' '));
    }
    return out;
  }
  const WORD_ROWS = setWord(WORD);
  const WORD_COLS = WORD_ROWS[0].length;

  // ---------- состояние ----------
  let W = 0, H = 0, dpr = 1;
  let cols = 0, rows = 0, n = 0, cw = 0, ch = 0, cwD = 0, chD = 0, offX = 0;
  let S = 1, cx = 0, cy = 0;
  let atlas = null, glyphIx = {}, ramp = [], edgeIx = [], scramble = [];
  let B, HOTM, DIRC, INS, OCC, LMASK, EM, DITH, HSH, exCol, yUc, yLc, yUr, yLr, sUc, sLc, shUc, shLc, yCc;
  let streams = [], evs = [], nextEvAt = 4.8, lashes = [], lastEvS = -1;
  const noticed = new Set();
  const WAVE_V = 1100; // скорость волны, пикселей в секунду
  const RING_W = [0.55, -0.4, 0.3, -0.22]; // скорости колец цифр, рад/с
  const RING_B = [0.8, 0.5, 0.66, 0.85];   // их яркость
  const lineCache = new Map();
  let glowImg = null;

  const gaze = { x: 0, y: 0.2, tx: 0, ty: 0.2 };
  let pupil = 0.58;
  let split = 0;            // расщепление зрачка, 0..1
  let wc0 = 0, wr0 = 0;     // левый верхний угол надписи в сетке
  let glitch = 0, glitchAt = 7; // сбой надписи: сколько ещё длится и когда следующий
  let waveR = -1, waveAmp = 0; // волна по логам: радиус в пикселях и сила
  let hexIx = [];
  let flare = 0;            // вспышка радужки, когда найдена ошибка
  let ptime = 0;            // часы импульсов в радужке, на вспышке идут быстрее
  let memX = -9, memBlink = false; // край третьего века, -9 значит убрано
  let yBr, sBr, wBr;
  let open = 0;
  let blinkAt = 4.2, blinkT = -1, blinkDouble = false;
  let wanderAt = 0, microAt = 0, mx = 0, my = 0;
  const looks = []; // очередь взглядов: куда и на сколько
  let sim = 0, last = 0, running = false, visible = true, readyDone = false;

  // ---------- атлас символов ----------
  function buildAtlas() {
    let ascii = '';
    for (let c = 33; c < 127; c++) ascii += String.fromCharCode(c);
    let ru = 'ёЁ';
    for (let c = 0x410; c <= 0x44f; c++) ru += String.fromCharCode(c);
    const set = Array.from(new Set((CANDIDATES + EDGE + ascii + ru).split('')));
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
    hexIx = '0123456789ABCDEF'.split('').map((g) => glyphIx[g]);
    scramble = (CANDIDATES.slice(4) + '0123456789').split('').map((g) => glyphIx[g]);
    atlas = c;
    CURSOR = new Int16Array([glyphIx['_']]);
    STRIKE = new Int16Array(200).fill(glyphIx['-']);
    lineCache.clear();
    for (const e of evs) e.rows = null;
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
    INS = new Uint8Array(n);
    OCC = new Uint8Array(n);
    LMASK = new Float32Array(n).fill(1);
    EM = new Float32Array(n).fill(1);
    DITH = new Float32Array(n);
    HSH = new Float32Array(n);
    exCol = new Float32Array(cols);
    yUc = new Float32Array(cols);
    yLc = new Float32Array(cols);
    yUr = new Float32Array(cols);
    yLr = new Float32Array(cols);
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
    const copyTop = BARE ? H : copy.offsetTop;
    const topPad = BARE ? 10 : portrait ? 54 : 26;
    const wmW = WORD_COLS * cw;
    const wmH = BARE ? 0 : WORD_ROWS.length * ch;
    const wmTop = copyTop - (BARE ? 10 : clamp(H * 0.032, 14, 34)) - wmH;
    // глазу отводится место до надписи с запасом в строку; считаем его полный размах
    // с учётом того, что веки расходятся, когда он смотрит вверх или вниз
    const eyeAvail = Math.max(120, wmTop - topPad - (BARE ? 0 : ch * 1.2));
    const up = RING ? RO + 0.04 : BROW ? 0.56 : AU * 1.16 + 0.11;
    const dn = RING ? RO + 0.04 : AL * 1.3 + 0.05;
    S = Math.min(portrait ? W * 0.86 : W * 0.455, eyeAvail / (up + dn));
    cx = W / 2 - S * 0.02;
    cy = topPad + (eyeAvail - (up + dn) * S) / 2 + up * S;

    for (let c = 0; c < cols; c++) exCol[c] = ((c + 0.5) * cw + offX - cx) / S;

    // надбровный гребень: ломаная над верхним веком, толще в середине
    yBr = new Float32Array(cols); sBr = new Float32Array(cols); wBr = new Float32Array(cols);
    const BP = [[-1.06, 0.03], [-0.62, -0.2], [0.05, -0.475], [0.6, -0.5], [1.16, -0.27]];
    for (let c = 0; c < cols; c++) {
      const x = exCol[c];
      wBr[c] = 0;
      for (let j = 0; j < BP.length - 1; j++) {
        const a = BP[j], b = BP[j + 1];
        if (x < a[0] || x > b[0]) continue;
        const u = (x - a[0]) / (b[0] - a[0]);
        yBr[c] = a[1] + (b[1] - a[1]) * u;
        sBr[c] = (b[1] - a[1]) / (b[0] - a[0]);
        const along = (x - BP[0][0]) / (BP[BP.length - 1][0] - BP[0][0]);
        wBr[c] = 0.008 + 0.02 * Math.pow(Math.sin(Math.PI * along), 0.7);
      }
    }

    // надпись dozor встаёт в ту же сетку
    wc0 = Math.round((cx - wmW / 2 - offX) / cw);
    wr0 = Math.round(wmTop / ch);
    // потоки логов: колонки на всю высоту, у каждой своя скорость
    const ns = cols >= 150 ? 3 : cols >= 100 ? 2 : 1;
    const sw = Math.floor(cols / ns);
    streams = [];
    for (let i = 0; i < ns; i++) {
      streams.push({ x0: i * sw + 2, w: sw - 3, speed: [0.46, 0.38, 0.54][i % 3], alpha: [0.34, 0.27, 0.32][i % 3] });
    }

    // рядом с текстом, надписью и ссылкой логи гаснут, чтобы не мешать читать
    const hr = hero.getBoundingClientRect();
    const zones = [];
    const cr = copy.getBoundingClientRect();
    if (!BARE) {
      // в сервисе логи идут сквозь надпись и форму: тёмного пятна вокруг них нет
    }
    const repo = hero.querySelector('.repo');
    if (repo && !BARE) {
      const rr2 = repo.getBoundingClientRect();
      zones.push([rr2.left - hr.left, rr2.top - hr.top, rr2.right - hr.left, rr2.bottom - hr.top, 4, 22]);
    }
    for (let rr = 0; rr < rows; rr++) {
      const py = (rr + 0.5) * ch;
      for (let c = 0; c < cols; c++) {
        const px = (c + 0.5) * cw + offX;
        let m = 1;
        for (const z of zones) {
          const dx = Math.max(z[0] - px, 0, px - z[2]);
          const dy = Math.max(z[1] - py, 0, py - z[3]);
          m *= smooth(z[4], z[5], Math.hypot(dx, dy));
        }
        LMASK[rr * cols + c] = m;
      }
    }

    // ресницы: косые штрихи, все зачёсаны к внешнему углу и к нему же длиннее
    lashes = [];
    const NU = 11, NL = 5;
    for (let i = 0; i < NU; i++) {
      const f = (i + 0.5) / NU;
      lashes.push({ x: -0.42 + 1.4 * f, up: 1, len: 1.4 + 4.4 * Math.pow(f, 1.25) + hash3(i, 5, 77) * 1.4 });
    }
    for (let i = 0; i < NL; i++) {
      const f = (i + 0.5) / NL;
      lashes.push({ x: 0.36 + 0.62 * f, up: 0, len: 1.4 + 2.2 * f + hash3(i, 9, 77) });
    }
  }

  // ---------- сцена: глаз находит среди логов ошибку, dozor дописывает под ней вывод ----------
  let CURSOR = new Int16Array(1);
  let STRIKE = new Int16Array(200); // черта для зачёркивания
  const key = (s, k) => s * 100000 + k;
  function glyphs(text) {
    const g = new Int16Array(text.length);
    for (let i = 0; i < text.length; i++) g[i] = text[i] === ' ' ? -1 : (glyphIx[text[i]] ?? -1);
    return g;
  }
  // строка потока: первая строка текста по ширине колонки, у ошибки запоминаем, что это ошибка
  function lineFor(s, k) {
    const id = key(s, k);
    let L = lineCache.get(id);
    if (L === undefined) {
      if (lineCache.size > 1500) lineCache.clear();
      const text = lineText(s, k);
      if (!text) L = null;
      else if (text === 'E') L = { g: glyphs(wrap(errText(s, k), streams[s].w, 2)[0]), err: true };
      else L = { g: glyphs(text), err: false };
      lineCache.set(id, L);
    }
    return L;
  }
  // под найденной ошибкой строки раздвигаются: туда встают её продолжение и вывод
  function linePos(s, k, scroll) {
    let p = k + scroll;
    for (const e of evs) if (e.s === s && k > e.k) p += e.n * e.amt;
    return p;
  }
  function eventRows(e) {
    if (!e.rows) {
      const w = streams[e.s].w;
      const cont = wrap(errText(e.s, e.k), w, 2).slice(1);
      const ver = wrap(errVerdict(e.s, e.k), w, SIGN.length);
      e.rows = cont.concat(ver).map(glyphs);
      e.nc = cont.length;
      e.vl = ver.map((v) => v.length);
    }
    return e.rows;
  }

  // ищет на экране свободно лежащие ошибки и берёт от одной до трёх сразу
  function tryNotice(t) {
    const cands = [];
    for (let s = 0; s < streams.length; s++) {
      const st = streams[s];
      const scroll = t * st.speed;
      const kmin = Math.ceil(-scroll), kmax = Math.floor(rows - scroll);
      for (let k = kmin; k <= kmax; k++) {
        const L = lineFor(s, k);
        if (!L || !L.err || noticed.has(key(s, k))) continue;
        const n = wrap(errText(s, k), st.w, 2).length - 1 + wrap(errVerdict(s, k), st.w, SIGN.length).length;
        const r = Math.floor(linePos(s, k, scroll));
        if (r < 2 || r + n + 2 >= rows) continue;
        let ok = true;
        for (let rr = r; rr <= r + n + 1 && ok; rr++) {
          for (const cc of [st.x0 + 2, st.x0 + (st.w >> 1)]) {
            const i = rr * cols + cc;
            if (OCC[i] === 1 || LMASK[i] * EM[i] < 0.6) { ok = false; break; }
          }
        }
        if (ok) cands.push({ s, k, n, r });
      }
    }
    if (!cands.length) return false;
    for (let i = cands.length - 1; i > 0; i--) {
      const j = Math.floor(Math.random() * (i + 1));
      [cands[i], cands[j]] = [cands[j], cands[i]];
    }
    const roll = Math.random();
    const want = roll < 0.3 ? 1 : roll < 0.6 ? 2 : roll < 0.85 ? 3 : 4;
    const posOf = (c) => [(streams[c.s].x0 + streams[c.s].w * 0.3) * cw + offX, (c.r + 0.5) * ch];
    const allowed = (c, picks) => {
      // в одной колонке блоки не должны наезжать друг на друга
      if (picks.some((q) => q.s === c.s && Math.abs(q.r - c.r) < q.n + c.n + 4)) return false;
      // не берём ошибку того же вида, что уже разобрана недавно, и не лезем вплотную к старому блоку
      const kind = errIdx(c.s, c.k);
      if (picks.some((q) => errIdx(q.s, q.k) === kind)) return false;
      return !evs.some((e) => (t - e.t0 < 40 && errIdx(e.s, e.k) === kind) || (e.s === c.s && Math.abs(e.k - c.k) < 6));
    };
    const picks = [];
    while (picks.length < want) {
      // каждая следующая как можно дальше от уже выбранных: одна сверху слева, другая снизу справа
      let best = null, bestD = -1;
      for (const c of cands) {
        if (picks.includes(c) || !allowed(c, picks)) continue;
        let d = 1e9;
        if (!picks.length) d = (c.s === lastEvS ? 0 : 1) + Math.random();
        else { const p = posOf(c); for (const q of picks) { const u = posOf(q); d = Math.min(d, Math.hypot(p[0] - u[0], p[1] - u[1])); } }
        if (d > bestD) { bestD = d; best = c; }
      }
      if (!best) break;
      picks.push(best);
    }
    if (!picks.length) return false;
    // обходит по кругу, начиная с первой выбранной
    const a0 = Math.atan2(posOf(picks[0])[1] - cy, posOf(picks[0])[0] - cx);
    const ang = (c) => { const p = posOf(c); return (Math.atan2(p[1] - cy, p[0] - cx) - a0 + TAU) % TAU; };
    picks.sort((p, q) => ang(p) - ang(q));
    const cps = [40, 52, 62, 70][picks.length - 1];
    const batch = [];
    for (const c of picks) {
      noticed.add(key(c.s, c.k));
      // глаз уже смотрит на первую, а загораются все, когда до них доходит волна
      const p = posOf(c);
      const lit = WAVE ? t + 0.3 + Math.hypot(p[0] - cx, p[1] - cy) / WAVE_V : t + 0.7;
      const e = { s: c.s, k: c.k, n: c.n, amt: 0, t0: t, lit, cps, batch, fix: errFixed(c.s, c.k), typeAt: -1, doneAt: -1, endAt: -1, rows: null };
      batch.push(e);
      evs.push(e);
    }
    batch.waveEnd = Math.max(...batch.map((e) => e.lit));
    lastEvS = picks[picks.length - 1].s;
    return true;
  }

  function updateEvents(t, T) {
    if (!LOGS || !streams.length) return null;
    evs = evs.filter((e) => linePos(e.s, e.k, t * streams[e.s].speed) < rows + 2);
    const busy = evs.some((e) => e.endAt < 0 || t < e.endAt);
    if (T > nextEvAt && !busy && tryNotice(t)) nextEvAt = T + 7 + Math.random() * 6;
    // находки одной вспышки разбираются по очереди: глаз смотрит на одну, пока под ней
    // не допечатается ответ, и только потом переходит к следующей
    let focus = null;
    for (const e of evs) {
      if (e.endAt > 0 && t > e.endAt) continue;
      eventRows(e);
      e.amt = smooth(e.lit + 0.1, e.lit + 0.5, t);
      const i = e.batch.indexOf(e);
      const prev = i > 0 ? e.batch[i - 1] : null;
      const ready = prev ? prev.doneAt > 0 && t > prev.doneAt + 0.55 : t > e.lit + 0.75;
      if (e.typeAt < 0 && t > e.lit + 0.3 && ready) e.typeAt = t;
      if (e.typeAt > 0 && e.doneAt < 0 && (t - e.typeAt) * e.cps >= e.vl.reduce((a, b) => a + b, 0)) {
        e.doneAt = t;
        tail.target = ERRS[errIdx(e.s, e.k)][4];
        // подсветка у всей серии гаснет вместе, когда разобрана последняя
        if (i === e.batch.length - 1) for (const q of e.batch) q.endAt = t + 3.0;
      }
      if (!focus && (e.doneAt < 0 || t < e.doneAt + 0.4)) focus = e;
    }
    if (!focus) return null;
    const st = streams[focus.s];
    const headPos = linePos(focus.s, focus.k, t * st.speed);
    if (focus.typeAt < 0) return [(st.x0 + st.w * 0.45) * cw + offX, (headPos + 0.5) * ch];
    let typed = (t - focus.typeAt) * focus.cps;
    let j = 0;
    while (j < focus.vl.length - 1 && typed > focus.vl[j]) { typed -= focus.vl[j]; j++; }
    return [(st.x0 + Math.min(typed, focus.vl[j])) * cw + offX, (headPos + 1 + focus.nc + j + 0.5) * ch];
  }

  // ---------- движение ----------
  function updateState(t, dt, T) {
    const watch = updateEvents(t, T);
    // куда смотреть
    const intro = T < 3.0;
    if (intro) {
      if (T < 1.55) { gaze.tx = 0; gaze.ty = 0.22; }
      else if (T < 2.0) { gaze.tx = -0.78; gaze.ty = 0.02; }
      else if (T < 2.5) { gaze.tx = 0.78; gaze.ty = -0.02; }
      else { gaze.tx = 0; gaze.ty = 0; }
    } else if (watch) {
      // увидел ошибку: смотрит на неё, потом ведёт взгляд за строкой разбора
      looks.length = 0; wanderAt = t + 0.5;
      const dx = (watch[0] - cx) / (W * 0.42);
      const dy = (watch[1] - cy) / (H * 0.42);
      gaze.tx = clamp((dx / (1 + Math.abs(dx) * 0.55)) * 1.25, -1, 1);
      gaze.ty = clamp((dy / (1 + Math.abs(dy) * 0.55)) * 1.25, -1, 1);
    } else if (t > wanderAt) {
      // сам осматривается, за курсором не следит. Ходы идут сериями: посмотрел прямо,
      // провёл взглядом из стороны в сторону, покосился в угол, глянул вверх или вниз
      if (!looks.length) {
        const r = Math.random(), side = Math.random() < 0.5 ? -1 : 1;
        const hold = (a, b) => a + Math.random() * (b - a);
        if (r < 0.3) looks.push([0, 0, hold(1.2, 2.6)]);
        else if (r < 0.6) {
          const y = (Math.random() - 0.5) * 0.3;
          looks.push([-0.8 * side, y, hold(0.45, 0.8)], [0.8 * side, y, hold(0.45, 0.8)], [0, 0, hold(0.7, 1.5)]);
        } else if (r < 0.8) {
          looks.push([(Math.random() * 2 - 1) * 0.85, (Math.random() * 2 - 1) * 0.6, hold(0.6, 1.3)], [0, 0, hold(0.6, 1.4)]);
        } else if (r < 0.92) {
          looks.push([(Math.random() - 0.5) * 0.4, side * 0.8, hold(0.5, 1.0)], [0, 0, hold(0.6, 1.2)]);
        } else {
          // быстро оглядывается: три коротких взгляда подряд
          for (let i = 0; i < 3; i++) looks.push([(Math.random() * 2 - 1) * 0.8, (Math.random() * 2 - 1) * 0.5, hold(0.22, 0.4)]);
          looks.push([0, 0, hold(0.8, 1.5)]);
        }
      }
      const l = looks.shift();
      gaze.tx = l[0]; gaze.ty = l[1];
      wanderAt = t + l[2];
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
    if (T > 3.2 && !RING) {
      if (blinkT < 0 && t > blinkAt) {
        blinkT = 0;
        // через раз моргает третьим веком: плёнка проходит по глазу сбоку
        memBlink = MEM && blinkAt > 0 && Math.random() < 0.55;
        blinkDouble = !memBlink && Math.random() < 0.18;
      }
      if (blinkT >= 0 && memBlink) {
        blinkT += dt;
        const c = 0.2, hold = 0.07, op = 0.34;
        let p;
        if (blinkT < c) p = smooth(0, c, blinkT);
        else if (blinkT < c + hold) p = 1;
        else if (blinkT < c + hold + op) p = 1 - smooth(c + hold, c + hold + op, blinkT);
        else { p = -1; blinkT = -1; blinkAt = t + 2.8 + Math.random() * 5.5; }
        memX = p < 0 ? -9 : -1.15 + 2.6 * p;
      } else if (blinkT >= 0) {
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
    let pt = PB + 0.022 * Math.sin(t * 0.9) + 0.012 * Math.sin(t * 2.3 + 1);
    if (T < 0.9) pt = 0.58;
    if (watch) pt = PB * 0.38;
    split += ((SPLIT && watch ? 1 : 0) - split) * (1 - Math.exp(-dt * 7));
    pupil += (pt - pupil) * (1 - Math.exp(-dt * (watch ? 9 : 3.2)));
    flare *= Math.exp(-dt / 0.75);
    ptime += dt * (1 + 3.5 * flare);
    // надпись подлагивает раз в 4–10 секунд на долю секунды
    if (glitch > 0) glitch -= dt;
    else if (T > 4 && t > glitchAt) { glitch = 0.1 + Math.random() * 0.2; glitchAt = t + 4 + Math.random() * 6; }
  }

  // ---------- поле яркости ----------
  function field(t, T) {
    // углы небольшие, чтобы радужка не уходила под веки даже при взгляде в самый угол экрана
    const yaw = gaze.x * 0.4, pitch = gaze.y * 0.13;
    const gx = Math.sin(yaw) * Math.cos(pitch), gy = Math.sin(pitch), gz = Math.cos(yaw) * Math.cos(pitch);
    const rl = Math.hypot(gz, gx) || 1;
    const rx = gz / rl, rz = -gx / rl;
    const ux = gy * rz, uy = gz * rx - gx * rz, uz = -gy * rx;
    const k = 1 - open;
    const down = Math.max(0, gaze.y), up = Math.max(0, -gaze.y);
    const lineP = T < 0.6 ? smooth(0, 0.55, T) * 1.06 : 2;
    const browAmp = smooth(0.8, 1.9, T);
    INS.fill(0);
    EM.fill(1);

    for (let c = 0; c < cols; c++) {
      const x = exCol[c];
      let su = upShape(x), sl = loShape(x);
      // веки идут за взглядом: вниз опускается нижнее, вверх поднимается верхнее
      let yuo = lidBase(x) - AU * su * (1 - 0.14 * down + 0.16 * up);
      let ylo = lidBase(x) + AL * sl * (1 + 0.3 * down - 0.1 * up);
      if (RING) {
        // круглая оправа вместо век
        const a = RO * RO - x * x;
        const h = a > 0 ? Math.sqrt(a) : 0;
        yuo = EY0 - h; ylo = EY0 + h; su = sl = h / RO;
      }
      yUr[c] = yuo; yLr[c] = ylo;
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
        let b = 0, hot = 0, dir = -1, iris = 0;
        if (x <= -1.3 || x >= 1.3 || Math.abs(x) > lineP) { B[i] = 0; HOTM[i] = 0; DIRC[i] = -1; continue; }

        if (x > -1 && x < 1) {
          const yu = yUc[c], yl = yLc[c];
          if (y > yu && y < yl) {
            INS[i] = 1;
            EM[i] = 0;
            const yy = y - EY0;
            const rr = x * x + yy * yy;
            if (rr < RE2) {
              const z = Math.sqrt(RE2 - rr);
              const sph = z / RE;
              const cosd = (x * gx + yy * gy + z * gz) / RE;
              if (cosd > COS_A) {
                // радужка
                iris = 1;
                const rho = Math.acos(cosd > 1 ? 1 : cosd) / IRIS_A;
                const pr = x * rx + z * rz;
                const pu = x * ux + yy * uy + z * uz;
                const len = Math.hypot(pr, pu) || 1;
                const ct = pr / len, st = pu / len;
                // зрачок: вертикальная щель или круг, pd это расстояние до его края
                let pd;
                if (SLIT) {
                  const lx = rho * ct, ly = Math.abs(rho * st), hh = 0.8;
                  pd = ly < hh ? Math.abs(lx) - rp * 0.42 * (1 - sq(ly / hh)) : Math.hypot(lx, ly - hh);
                  if (split > 0.02) {
                    // ещё две щели по бокам, расходятся от центральной
                    const off = 0.24 * split, h2 = 0.62;
                    const ax = Math.abs(Math.abs(lx) - off);
                    const p2 = ly < h2 ? ax - rp * 0.42 * split * (1 - sq(ly / h2)) : Math.hypot(ax, ly - h2);
                    if (p2 < pd) pd = p2;
                  }
                } else pd = rho - rp;

                if (V.iris === 'rings') {
                  // кольца из цифр: соседние вращаются в разные стороны, на вспышке быстрее
                  const phi = Math.atan2(st, ct);
                  const Rpx = RI * S;
                  b = 0.02;
                  for (let q = 0; q < 4; q++) {
                    const rc = 0.36 + q * 0.18;
                    if (Math.abs(rho - rc) > 0.062) continue;
                    const nn = Math.max(8, Math.floor((TAU * rc * Rpx) / cw));
                    const rot = ptime * RING_W[q];
                    const idx = Math.floor(((phi + rot) / TAU) * nn);
                    const sub = Math.floor((rho * Rpx) / cw);
                    const hv = hash3(q * 97 + sub, idx, 5);
                    b = RING_B[q] * (0.55 + 0.45 * hash3(q, idx, 9));
                    dir = 8 + ((hv * 16) | 0);
                  }
                  const pring = Math.exp(-sq((pd - 0.05) / 0.038)) * 0.95;
                  if (pring > b) { b = pring; dir = -1; }
                  b *= smooth(-0.02, 0.035, pd);
                } else if (V.iris === 'neural') {
                  const lx = rho * ct, ly = rho * st;
                  const ti = clamp(((ly * 0.5 + 0.5) * NT) | 0, 0, NT - 1) * NT + clamp(((lx * 0.5 + 0.5) * NT) | 0, 0, NT - 1);
                  // слабый фон, чтобы радужка оставалась диском
                  b = 0.02 + 0.045 * Math.exp(-Math.max(0, pd) / 0.45);
                  const si = netSeg[ti];
                  if (si >= 0) {
                    const g = SEGS[si], sd = netDist[ti];
                    // связь: ровный тонкий штрих по её направлению
                    if (sd < 0.034) { b = 0.3; dir = g.dir; }
                    // импульс бежит по связи к зрачку, на вспышке их вдвое больше
                    const up = (ptime * g.sp + g.ph) % 1;
                    let pv = Math.exp(-sq(((netU[ti] - up) * g.len) / 0.075));
                    if (flare > 0.05) pv = Math.max(pv, Math.exp(-sq(((netU[ti] - ((up + 0.5) % 1)) * g.len) / 0.075)) * Math.min(1, flare * 2));
                    pv *= sd < 0.05 ? 0.95 : 0;
                    if (pv > b) { b = pv; dir = -1; }
                  }
                  if (netNode[ti] < 0.075) { b = Math.max(b, 0.86); dir = -1; }
                  const rim = Math.exp(-sq((rho - 0.95) / 0.04)) * 0.78;
                  const pring = Math.exp(-sq((pd - 0.05) / 0.038)) * 0.95;
                  if (rim > b) { b = rim; dir = -1; }
                  if (pring > b) { b = pring; dir = -1; }
                  b *= smooth(-0.02, 0.035, pd);
                } else if (V.iris === 'fibers') {
                  const f1 = n3(ct * 5.5 + 11, st * 5.5 + 7, rho * 1.1 + t * 0.05);
                  const f2 = n3(ct * 15 + 3, st * 15 + 5, rho * 2.2 - t * 0.08);
                  const f3 = n3(ct * 34, st * 34, rho * 3.6 + t * 0.04);
                  let fib = 0.38 * f1 + 0.37 * f2 + 0.25 * f3;
                  fib = smooth(0.3, 0.72, fib);
                  // ярче всего у зрачка, к краю радужка гаснет, волокна дают лучи
                  const fall = Math.exp(-Math.max(0, pd) / 0.6);
                  b = fall * (0.24 + 0.95 * fib);
                  b *= 1 - 0.45 * smooth(0.76, 0.92, rho);
                  // штрихи радужки идут по радиусу, границы секторов размыты
                  const ang = Math.atan2(y - icy, x - icx) + (DITH[i] - 0.5) * 0.55;
                  dir = DIRMAP[((Math.round(ang / (Math.PI / 4)) % 4) + 4) % 4];
                  // ободок радужки и край зрачка плотные
                  const rim = Math.exp(-sq((rho - 0.95) / 0.04)) * (0.72 + 0.25 * fib);
                  const pring = Math.exp(-sq((pd - 0.05) / 0.038)) * 0.95;
                  if (rim > b) { b = rim; if (rim > 0.45) dir = -1; }
                  if (pring > b) { b = pring; if (pring > 0.45) dir = -1; }
                  b *= smooth(-0.02, 0.035, pd);
                } else if (V.iris === 'aperture') {
                  // объектив: лепестки диафрагмы закручены к зрачку
                  const phi = Math.atan2(st, ct);
                  const aa = (phi * 3.5) / Math.PI + (rho - rp) * 2.1;
                  const blade = Math.exp(-sq((aa - Math.round(aa)) / 0.07));
                  b = 0.05 + 0.62 * blade;
                  const rim = Math.exp(-sq((rho - 0.95) / 0.04)) * 0.85;
                  const mid = Math.exp(-sq((rho - 0.7) / 0.018)) * 0.42;
                  const pring = Math.exp(-sq((pd - 0.05) / 0.038)) * 0.95;
                  b = Math.max(b, rim, mid, pring);
                  b *= smooth(-0.02, 0.035, pd);
                } else {
                  // радар: кольца, перекрестие, вращающийся луч и отметки целей
                  const phi = Math.atan2(st, ct);
                  const lx = rho * ct, ly = rho * st;
                  const d = (((t * 1.4 - phi) % TAU) + TAU) % TAU;
                  b = Math.max(
                    Math.exp(-sq((rho - 0.34) / 0.02)) * 0.4,
                    Math.exp(-sq((rho - 0.67) / 0.02)) * 0.4,
                    Math.exp(-sq((rho - 0.96) / 0.03)) * 0.85,
                    Math.exp(-sq(lx / 0.018)) * 0.3,
                    Math.exp(-sq(ly / 0.03)) * 0.3,
                    Math.exp(-d / 0.8) * 0.6,
                    d < 0.07 ? 0.95 : 0
                  );
                  if (hash3(Math.floor(lx * 9 + 40), Math.floor(ly * 9 + 40), 3) > 0.92) b = Math.max(b, Math.exp(-d / 2.4));
                  if (rho < 0.07) b = 1;
                }
              } else {
                // склера
                b = 0.016 + 0.06 * Math.pow(sph, 2.2);
                b *= 0.55 + 0.9 * n3(x * 7 + 40, y * 7, 3.3);
                if (V.veins) {
                  // прожилки: тонкие извилистые линии, гуще к уголкам
                  const v1 = 1 - Math.abs(2 * n3(x * 4.2 + 9, y * 7.5 + 3, 1.7) - 1);
                  const v2 = 1 - Math.abs(2 * n3(x * 9 + 2, y * 15 + 8, 5.1) - 1);
                  const away = smooth(1.05, 2.3, Math.acos(cosd > 1 ? 1 : cosd) / IRIS_A);
                  const vv = Math.max(smooth(0.8, 0.96, v1) * 0.62, smooth(0.84, 0.97, v2) * 0.4) * (0.35 + 0.65 * away);
                  if (vv > b) b = vv;
                }
              }
            } else b = 0.01;
            // вспышка: радужка разгорается, самые яркие места белеют
            if (iris && flare > 0.02 && b > 0.03) {
              b = Math.min(1, b * (1 + 0.85 * flare) + 0.05 * flare);
              if (flare > 0.45 && b > 0.93) hot = 1;
            }
            // тень от век
            b *= 0.45 + 0.55 * smooth(0, 0.1, y - yu);
            b *= 0.6 + 0.4 * smooth(0, 0.05, yl - y);
            // блики
            const d1 = sq((x - s1x) / 0.064) + sq((y - s1y) / 0.05);
            if (SPEC && d1 < 2.2 && V.iris !== 'radar') {
              const sp = Math.exp(-d1 * d1 * 0.9) * 1.25;
              if (sp > b) { b = sp; dir = -1; if (sp > 0.6) hot = 1; }
            }
            // третье веко: полупрозрачная плёнка с ярким краем, идёт от внутреннего угла
            if (memX > -2) {
              const xe = memX - 2.4 * sq(y - EY0);
              if (x < xe) {
                b = 0.17 + 0.3 * b + 0.07 * n3(x * 16, y * 16, 2.2);
                hot = 0; dir = -1;
              }
              const eb = Math.exp(-sq((x - xe) / 0.024)) * 0.9;
              if (eb > b) { b = eb; hot = 0; dir = -1; }
            }
          } else {
            // вокруг глаза логи гаснут: он сидит в тёмном пятне
            // (считаем от открытого глаза, чтобы при моргании логи не проступали на веке)
            const yur = yUr[c], ylr = yLr[c];
            EM[i] = y > yur && y < ylr ? 0 : smooth(0.015, 0.27, y < yur ? yur - y : y - ylr);
            // снаружи: без фона логов оставляем лёгкую дымку, с логами только складку века
            if (!LOGS) {
              const da = y < yu ? yu - y : y - yl;
              const arc = Math.max(0, 1 - x * x);
              const smoke = 0.3 + 1.4 * n3(x * 2.6 + t * 0.04, y * 2.6, t * 0.06);
              b = (y < yu ? 0.075 * Math.exp(-da / 0.11) : 0.04 * Math.exp(-da / 0.07)) * smoke * (0.25 + 0.75 * arc);
            }
            if (BROW && wBr[c] > 0) {
              const db = (y - yBr[c]) / Math.sqrt(1 + sq(sBr[c]));
              const bb = Math.exp(-sq(db / wBr[c])) * 0.62 * browAmp;
              if (bb > b) b = bb;
            } else if (CREASE) {
              const dc = y - yCc[c];
              const lc = Math.exp(-sq(dc / 0.01)) * 0.34 * Math.pow(Math.max(0, 1 - x * x), 0.8) * (1 - 0.9 * k);
              if (lc > b) b = lc;
            }
          }
          // линии век
          if (!RING || Math.abs(x) < RO * 0.96) {
            const su = shUc[c], sl = shLc[c];
            const du = (y - yu) / Math.sqrt(1 + sq(sUc[c]));
            const lu = Math.exp(-sq(du / (0.017 + 0.009 * su))) * (0.62 + 0.38 * su);
            if (lu > b) b = lu;
            const dl = (y - yl) / Math.sqrt(1 + sq(sLc[c]));
            const ll = Math.exp(-sq(dl / (0.013 + 0.003 * sl))) * (RING ? 0.62 + 0.38 * sl : 0.4 + 0.26 * sl + 0.3 * k);
            if (ll > b) b = ll;
          }
          if (RING) {
            // оправа рисуется по окружности, чтобы бока не рвались
            const r0 = Math.hypot(x, y - EY0);
            const rb = Math.exp(-sq((r0 - RO) / 0.017)) * 0.85 * smooth(0.8, 1, open);
            if (rb > b) b = rb;
            if (!INS[i]) EM[i] = smooth(0.015, 0.27, r0 - RO);
          }
        } else {
          // за уголками только концы надбровного гребня, логи здесь тоже приглушены
          if (BROW && wBr[c] > 0) {
            const db = (y - yBr[c]) / Math.sqrt(1 + sq(sBr[c]));
            b = Math.exp(-sq(db / wBr[c])) * 0.62 * browAmp;
          }
          const ex = x < 0 ? -1 : 1;
          EM[i] = RING ? smooth(0.015, 0.27, Math.hypot(x, y - EY0) - RO) : smooth(0.015, 0.27, Math.hypot(x - ex, y - lidBase(ex)));
        }
        B[i] = b > 1 ? 1 : b;
        HOTM[i] = hot;
        DIRC[i] = dir;
      }
    }

    // ресницы: по одной ячейке на строку, наклон совпадает с наклоном символа
    if (LASHES && open > 0.08) {
      for (const l of lashes) {
        if (Math.abs(l.x) > lineP) continue;
        const c0 = clamp(Math.round((l.x * S + cx - offX) / cw - 0.5), 1, cols - 2);
        const r0 = Math.floor(((l.up ? yUc[c0] : yLc[c0]) * S + cy) / ch);
        const len = l.len * (0.3 + 0.7 * open);
        const steps = Math.ceil(len);
        for (let j = 1; j <= steps; j++) {
          const c = c0 + j, r = l.up ? r0 - j : r0 + j;
          if (c >= cols || r < 0 || r >= rows) break;
          const i = r * cols + c;
          if (INS[i] || B[i] > 0.34) continue;
          const bb = 0.14 + 0.6 * Math.pow(Math.max(0, 1 - (j - 1) / len), 0.9);
          B[i] = bb; DIRC[i] = l.up ? 6 : 7; HOTM[i] = 0;
        }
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
          if (d >= 8) {
            gi = hexIx[d - 8];
            alpha = clamp(0.25 + b * 0.95, 0, 1);
          } else if (d >= 4) {
            gi = edgeIx[d - 4];
            alpha = clamp(0.3 + b * 0.9, 0, 1);
          } else if (d >= 0 && b > 0.1 && b < 0.5) {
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
      gd[o + 3] = glow > 0 ? Math.min(255, Math.pow(glow, 1.35) * (DIRC[i] >= 0 && (DIRC[i] < 4 || DIRC[i] >= 8) ? 330 : 255)) : 0;

      if (gi >= 0 && alpha > 0.02) {
        const r = (i / cols) | 0, c = i - r * cols;
        ctx.globalAlpha = alpha;
        ctx.drawImage(atlas, gi * cwD, row * chD, cwD, chD, c * cwD, r * chD, cwD, chD);
        OCC[i] = 1;
      } else OCC[i] = INS[i];
    }
    drawWord(t, T, gd);
    if (LOGS) { if (NERVE) drawNerves(t, gd); drawLogs(t, T, gd); }
    ctx.globalAlpha = 1;
    gctx.putImageData(glowImg, 0, 0);
  }

  // нерв: ломаная из символов от глаза к найденной строке, по ней бежит импульс
  function drawNerves(t, gd) {
    const top = ramp.length - 1;
    for (const e of evs) {
      const fade = e.endAt < 0 ? 1 : 1 - smooth(e.endAt - 1.4, e.endAt, t);
      if (t < e.t0 + 0.2 || fade <= 0.01) continue;
      const st = streams[e.s];
      const L = lineFor(e.s, e.k);
      if (!L) continue;
      const xa = st.x0, xb = st.x0 + Math.min(L.g.length, st.w);
      const lp = linePos(e.s, e.k, t * st.speed);
      let r1 = Math.round(lp);
      const cxc = Math.round((cx - offX) / cw);
      const above = (r1 + 0.5) * ch < cy;
      let c0, r0, c1;
      const cornerL = Math.round((cx - S - offX) / cw) - 1, cornerR = Math.round((cx + S - offX) / cw) + 1;
      if ((cxc >= xa - 3 && cxc <= xb + 3) || cornerL < 2 || cornerR > cols - 3) {
        // строка над или под глазом: нерв идёт от середины века
        c0 = c1 = clamp(cxc, xa, xb);
        r0 = Math.round(((above ? yUr[c0] : yLr[c0]) * S + cy) / ch) + (above ? -2 : 2);
        // подходит к блоку снаружи и не режет текст: снизу под вывод, сверху над строкой
        r1 = above ? Math.ceil(lp + e.n * e.amt) + 1 : Math.floor(lp) - 1;
      } else if (xb < cxc) {
        c0 = cornerL; r0 = Math.round((cy + lidBase(-1) * S) / ch); c1 = Math.max(1, xa - 1);
      } else {
        c0 = cornerR; r0 = Math.round((cy + lidBase(1) * S) / ch); c1 = Math.min(cols - 3, xb + 1);
      }
      // путь: горизонталь, диагональ, горизонталь (или вертикали, если строка почти над глазом)
      const dx = c1 - c0, dy = r1 - r0;
      const sx = Math.sign(dx), sy = Math.sign(dy), ax = Math.abs(dx), ay = Math.abs(dy);
      const dg = Math.min(ax, ay), rest = Math.max(ax, ay) - dg;
      const p1 = Math.round(rest * 0.35);
      const cells = [];
      let c = c0, r = r0;
      const straight = ax >= ay ? [sx, 0, 0] : [0, sy, 1];
      const diag = [sx, sy, sx * sy > 0 ? 3 : 2];
      const run = (n, d) => { for (let i = 0; i < n; i++) { c += d[0]; r += d[1]; cells.push(c, r, d[2]); } };
      run(p1, straight); const b1 = cells.length / 3 - 1;
      run(dg, diag); const b2 = cells.length / 3 - 1;
      run(rest - p1, straight);
      const N = cells.length / 3;
      if (!N) continue;
      const grown = smooth(e.t0 + 0.2, e.lit, t) * N;
      // импульсы идут от строки к глазу, пока dozor пишет вывод
      const active = t >= e.lit && (e.doneAt < 0 || t < e.doneAt + 0.6);
      const q = active ? (1 - (((t - e.lit) * 1.25) % 1)) * N : -99;
      for (let i = 0; i < N && i < grown; i++) {
        const cc = cells[i * 3], rr = cells[i * 3 + 1];
        if (cc < 0 || cc >= cols || rr < 0 || rr >= rows) continue;
        const idx = rr * cols + cc;
        if (OCC[idx] === 1) continue;
        const node = i === b1 || i === b2 || i === N - 1;
        const pulse = Math.exp(-sq((i - q) / 2.2));
        const tip = i > grown - 1.5 && t < e.lit ? 1 : 0;
        const hot = pulse > 0.35 || tip ? 1 : 0;
        ctx.globalAlpha = Math.min(1, (node ? 0.95 : 0.5) + 0.5 * pulse + 0.4 * tip) * fade * Math.max(0.25, LMASK[idx]);
        const gi = node || pulse > 0.6 ? ramp[top] : edgeIx[cells[i * 3 + 2]];
        ctx.drawImage(atlas, gi * cwD, hot * chD, cwD, chD, cc * cwD, rr * chD, cwD, chD);
        OCC[idx] = 1;
        const o = idx * 4 + 3, gl = (node ? 110 : 55) * fade + 120 * pulse;
        if (gd[o] < gl) gd[o] = gl;
      }
    }
  }

  // надпись dozor: проявляется слева направо из мусорных символов. Потом стоит спокойно,
  // но раз в несколько секунд её на мгновение «подлагивает»: пара строк съезжает вбок
  function drawWord(t, T, gd) {
    if (BARE) return;
    const wr = (T - 1.3) / 0.95;
    if (wr <= 0) return;
    const fq = Math.floor(t * 14), gs = Math.floor(t * 20), sn = scramble.length;
    const lag = glitch > 0;
    for (let rr = 0; rr < WORD_ROWS.length; rr++) {
      const line = WORD_ROWS[rr];
      const r = wr0 + rr;
      if (r < 0 || r >= rows) continue;
      const shift = lag && hash3(rr, gs, 71) < 0.5 ? Math.round((hash3(rr, gs, 73) - 0.5) * 9) : 0;
      for (let k = 0; k < line.length; k++) {
        if (line[k] === ' ') continue;
        const c = wc0 + k + shift;
        if (c < 0 || c >= cols) continue;
        const lead = (k / line.length) * 0.8 + hash3(k, rr, 17) * 0.2;
        let gi, alpha, glow, bright = 0;
        if (lead < wr) {
          gi = lag && hash3(k, rr, gs) < 0.1 ? scramble[(hash3(k, rr, gs + 3) * sn) | 0] : glyphIx[line[k]];
          alpha = 1; glow = 210; bright = 1; // вставшая на место буква светлая и светится: так надпись видна поверх логов
        } else if (lead < wr + 0.18) { gi = scramble[(hash3(k, rr, fq) * sn) | 0]; alpha = 0.5; glow = 20; }
        else continue;
        const i = r * cols + c;
        ctx.globalAlpha = alpha;
        ctx.drawImage(atlas, gi * cwD, bright * chD, cwD, chD, c * cwD, r * chD, cwD, chD);
        OCC[i] = 1;
        if (gd[i * 4 + 3] < glow) gd[i * 4 + 3] = glow;
      }
    }
  }

  // одна строка лога: едет плавно, поэтому перекрывает две соседние ячейки сетки
  function drawLine(g, x0, pos, limit, alpha, row, gd, glow, scr, fq) {
    const r0 = Math.floor(pos);
    if (r0 < -1 || r0 >= rows) return;
    // строка едет с точностью до долей пикселя, иначе при медленном движении она идёт рывками
    const yD = pos * chD;
    const fr = pos - r0;
    const rm = clamp(r0, 0, rows - 1) * cols, rn = clamp(r0 + 1, 0, rows - 1) * cols;
    const sn = scramble.length;
    const len = Math.min(g.length, limit);
    for (let j = 0; j < len; j++) {
      let gi = g[j];
      const c = x0 + j;
      if (gi < 0 || c < 0) continue;
      if (c >= cols) break;
      const i0 = r0 * cols + c;
      if ((r0 >= 0 && OCC[i0]) || (r0 + 1 < rows && OCC[i0 + cols])) continue;
      // затемнение у глаза и у текста берём между двумя строками сетки, чтобы яркость не скакала
      const m0 = LMASK[rm + c] * (glow ? 0.35 + 0.65 * EM[rm + c] : EM[rm + c]);
      const m1 = LMASK[rn + c] * (glow ? 0.35 + 0.65 * EM[rn + c] : EM[rn + c]);
      let a = alpha * (m0 + (m1 - m0) * fr);
      if (waveR > 0 && !glow) {
        // гребень волны: строки под ним на мгновение ярче
        const dW = Math.hypot((c + 0.5) * cw + offX - cx, (pos + 0.5) * ch - cy) - waveR;
        if (dW > -70 && dW < 40) a = Math.min(0.85, a * (1 + 5 * waveAmp * Math.exp(-sq(dW / (dW < 0 ? 38 : 16)))));
      }
      if (a < 0.02) continue;
      if (scr < 1 && hash3(c, 7, 31) > scr) gi = scramble[(hash3(c, r0, fq) * sn) | 0];
      ctx.globalAlpha = a > 1 ? 1 : a;
      ctx.drawImage(atlas, gi * cwD, row * chD, cwD, chD, c * cwD, yD, cwD, chD);
      if (glow > 1 && r0 >= 0) { const o = i0 * 4 + 3; if (gd[o] < glow) gd[o] = glow; }
    }
  }

  function drawLogs(t, T, gd) {
    const amp = T > 1.5 ? 1 : 0;
    if (amp <= 0) return;
    ctx.imageSmoothingEnabled = true; // нужно для движения между пикселями
    const fq = Math.floor(t * 14);
    waveR = -1;
    if (WAVE) {
      for (const e of evs) {
        const end = e.batch.waveEnd;
        if (t > e.t0 + 0.3 && t < end + 0.7) {
          waveR = (t - e.t0 - 0.3) * WAVE_V;
          waveAmp = 1 - smooth(end, end + 0.7, t);
        }
      }
    }

    for (let s = 0; s < streams.length; s++) {
      const st = streams[s];
      const scroll = t * st.speed;
      const kmin = Math.ceil(-1 - scroll) - 8, kmax = Math.floor(rows - scroll);
      for (let k = kmin; k <= kmax; k++) {
        const L = lineFor(s, k);
        if (!L) continue;
        const pos = linePos(s, k, scroll);
        const edge = smooth(-0.9, 0.5, pos) * (1 - smooth(rows - 6, rows - 2, pos));
        let a = st.alpha * amp * edge * (L.err ? 1.2 : 0.65 + 0.45 * hash3(s, k, 21));
        let ev = null;
        for (const e of evs) if (e.s === s && e.k === k && t >= e.lit) ev = e;
        if (!ev) {
          if (T < 4.2) {
            // появление: строки высыпаются сверху вниз, каждая быстро допечатывается из мусора
            const tl = T - 1.5 - (pos / rows) * 1.5;
            if (tl <= 0) continue;
            drawLine(L.g, st.x0, pos, Math.min(st.w, Math.floor(tl * 230)), a, 0, gd, 0, tl / 0.4, fq);
          } else drawLine(L.g, st.x0, pos, st.w, a, 0, gd, 0, 1, fq);
          continue;
        }

        // найденная ошибка: сама строка, её продолжение и вывод dozor под ней
        const rowsG = eventRows(ev);
        const hl = ev.endAt < 0 ? 1 : 1 - smooth(ev.endAt - 1.4, ev.endAt, t);
        const lit = (a * 1.5) + (1 - a * 1.5) * hl;
        // починенное: через полсекунды после ответа ошибку зачёркивает слева направо, и она тускнеет
        const okT = ev.fix && ev.doneAt > 0 ? t - ev.doneAt - 0.45 : -1;
        const ok = okT > 0;
        const dimF = ok ? 1 - 0.35 * smooth(0, 0.7, okT) : 1;
        const cRow = 0, vRow = 1, gl = 70 * dimF;
        const scr = (t - ev.lit) / 0.4;
        drawLine(L.g, st.x0, pos, st.w, lit * edge * dimF, cRow, gd, 1 + gl * hl, scr, fq);
        for (let j = 0; j < ev.nc; j++) {
          drawLine(rowsG[j], st.x0, pos + (1 + j) * ev.amt, st.w, lit * edge * ev.amt * dimF, cRow, gd, 1 + gl * hl, scr, fq);
        }
        if (ok) {
          // черта идёт по строкам ошибки одна за другой
          let cut = Math.floor(okT * 170);
          const sa = 0.55 * Math.max(0.5, hl) * edge;
          for (let j = 0; j <= ev.nc && cut > 0; j++) {
            const g = j ? rowsG[j - 1] : L.g;
            const len = Math.min(g.length, st.w);
            let from = 0;
            while (from < len && g[from] < 0) from++;
            drawLine(STRIKE, st.x0 + from, pos + j, Math.min(cut, len - from), sa, 0, gd, 1, 1, fq);
            cut -= len - from;
          }
        }
        if (ev.typeAt > 0) {
          let typed = Math.floor((t - ev.typeAt) * ev.cps);
          const va = (0.55 + 0.45 * hl) * edge;
          for (let j = 0; j < ev.vl.length; j++) {
            const p = pos + 1 + ev.nc + j;
            drawLine(rowsG[ev.nc + j], st.x0, p, typed, va, vRow, gd, 1 + 90 * hl, 1, fq);
            if (ev.doneAt < 0 && typed >= 0 && typed < ev.vl[j] && (fq & 1)) drawLine(CURSOR, st.x0 + typed, p, 1, va, 1, gd, 1, 1, fq);
            typed -= ev.vl[j];
            if (typed < 0) break;
          }
        }
      }
    }
    ctx.imageSmoothingEnabled = false;
  }

  // конец фразы под надписью: стирается и печатается заново, когда dozor что-то сделал
  const tailEl = document.getElementById('tail');
  const tail = { cur: tailEl ? tailEl.textContent : '', target: tailEl ? tailEl.textContent : '', acc: 0 };
  function updateTail(dt) {
    if (!tailEl || tail.cur === tail.target) { tail.acc = 0; return; }
    tail.acc += dt;
    for (;;) {
      const erase = !tail.target.startsWith(tail.cur);
      const step = erase ? 0.02 : 0.045;
      if (tail.acc < step || tail.cur === tail.target) break;
      tail.acc -= step;
      tail.cur = erase ? tail.cur.slice(0, -1) : tail.target.slice(0, tail.cur.length + 1);
    }
    tailEl.textContent = tail.cur;
  }

  // ---------- цикл ----------
  function tick(now) {
    if (!running) return;
    requestAnimationFrame(tick);
    if (!visible) { last = now; return; }
    const dt = Math.min(0.2, (now - last) / 1000);
    last = now;
    sim += dt;
    updateState(sim, dt, sim);
    updateTail(dt);
    draw(sim, sim);
    if (!readyDone && sim > 2.05) { readyDone = true; hero.classList.add('ready'); }
  }

  function still() {
    gaze.x = gaze.tx = 0; gaze.y = gaze.ty = 0;
    open = 1; pupil = PB;
    draw(12.3, 99);
    hero.classList.add('ready');
  }

  function start() {
    build();
    if (reduce) { still(); return; }
    last = performance.now();
    sim = 0;
    blinkAt = 4.4;
    running = true;
    requestAnimationFrame(tick);
  }

  let rz = 0;
  window.addEventListener('resize', () => {
    clearTimeout(rz);
    rz = setTimeout(() => { build(); if (reduce) still(); }, 80);
  });

  window.addEventListener('pointerdown', (e) => {
    // на нажатие рядом с глазом он моргает
    const r = hero.getBoundingClientRect();
    if (blinkT < 0 && Math.hypot(e.clientX - r.left - cx, e.clientY - r.top - cy) < S * 0.6) blinkAt = 0;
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
