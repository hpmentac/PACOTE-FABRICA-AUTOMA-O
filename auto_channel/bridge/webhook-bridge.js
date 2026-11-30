const childProcess = require("node:child_process");
const fs = require("node:fs");
const http = require("node:http");
const path = require("node:path");

const PACKAGE_DIR = path.resolve(__dirname, "..");
const DEFAULT_CONFIG = {
  host: "127.0.0.1",
  port: 5582,
  python: "python",
  inboxDir: path.join(PACKAGE_DIR, "runs", "_syntax_inbox"),
  jobsDir: path.join(PACKAGE_DIR, "jobs"),
  channelsDir: path.join(PACKAGE_DIR, "channels"),
  // defaultChannel PROPOSITALMENTE ausente: um canal sem config -> erro claro,
  // NUNCA vídeo errado (misroute silencioso pro drama). channelMap é opcional
  // (override manual) — a auto-descoberta de channels/*.json cobre o resto.
  defaultChannel: null,
  manageWorker: false,
  workerId: "w1",
  channelMap: {},
  extraArgs: [],
};

function slugify(value, fallback = "roteiro") {
  const normalized = String(value || "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/[^a-zA-Z0-9]+/g, "_")
    .replace(/^_+|_+$/g, "")
    .toLowerCase();
  return normalized || fallback;
}

// Chave de casamento tolerante: tira acento/espa\u00e7o/pontua\u00e7\u00e3o e min\u00fascula.
// "Ecos da Senzala" -> "ecosdasenzala" == slug do config. "Fatos Mec\u00e2nicos" ->
// "fatosmecanicos" == slug "fatos_mecanicos" reduzido. Assim o NOME do canal no
// Syntax casa com o arquivo de config SEM mapa manual.
function channelKey(value) {
  return String(value || "")
    .normalize("NFD")
    .replace(/[\u0300-\u036f]/g, "")
    .replace(/[^a-zA-Z0-9]+/g, "")
    .toLowerCase();
}

// Auto-descobre canais lendo channels/*.json: monta {channelKey -> slug}, casando
// tanto pelo campo `channel` (nome de exibi\u00e7\u00e3o) quanto pelo `slug`. Em colis\u00e3o
// (ex.: 3 configs "Fatos Mec\u00e2nicos"), o slug CAN\u00d4NICO (cujo channelKey == a chave)
// vence as variantes (_40min/_test).
function discoverChannelSlugs(channelsDir) {
  const map = {};
  let files = [];
  try {
    files = fs.readdirSync(channelsDir).filter((f) => f.endsWith(".json"));
  } catch (_e) {
    return map;
  }
  for (const f of files) {
    let cfg;
    try {
      cfg = JSON.parse(fs.readFileSync(path.join(channelsDir, f), "utf8"));
    } catch (_e) {
      continue;
    }
    const slug = String(cfg.slug || path.basename(f, ".json"));
    for (const name of [cfg.channel, slug]) {
      const key = channelKey(name);
      if (!key) continue;
      const incumbent = map[key];
      // can\u00f4nico (channelKey(slug) === key) tem prioridade sobre variantes
      if (!incumbent || (channelKey(slug) === key && channelKey(incumbent) !== key)) {
        map[key] = slug;
      }
    }
  }
  return map;
}

function loadConfig(configPath = path.join(__dirname, "bridge-config.json")) {
  if (!fs.existsSync(configPath)) {
    return {...DEFAULT_CONFIG};
  }
  const raw = JSON.parse(fs.readFileSync(configPath, "utf8"));
  return {
    ...DEFAULT_CONFIG,
    ...raw,
    channelMap: {...DEFAULT_CONFIG.channelMap, ...(raw.channelMap || {})},
    extraArgs: Array.isArray(raw.extraArgs) ? raw.extraArgs : DEFAULT_CONFIG.extraArgs,
  };
}

// Resolve o slug do canal a partir do NOME que o Syntax mandou. Ordem:
//   1) channelMap explícito (override manual, compat)
//   2) channelMap por chave tolerante
//   3) AUTO-DESCOBERTA de channels/*.json (o caminho normal — zero config manual)
//   4) defaultChannel (só se explicitamente setado no bridge-config)
// Nada casou -> "" (o chamador erra claro, NUNCA faz vídeo do canal errado).
function resolveChannel(payload, config) {
  const raw =
    payload.channel ||
    payload.canal ||
    payload.canal_pasta ||
    payload.channel_name ||
    "";
  if (raw && config.channelMap && config.channelMap[raw]) {
    return config.channelMap[raw];
  }
  const key = channelKey(raw);
  if (key && config.channelMap) {
    for (const [name, slug] of Object.entries(config.channelMap)) {
      if (channelKey(name) === key || channelKey(slug) === key) {
        return slug;
      }
    }
  }
  if (key) {
    const discovered = config._discovered
      || discoverChannelSlugs(config.channelsDir || DEFAULT_CONFIG.channelsDir);
    if (discovered[key]) return discovered[key];
  }
  return config.defaultChannel || "";
}

function scriptTextFromPayload(payload) {
  return String(
    payload.roteiro ||
    payload.script ||
    payload.script_text ||
    payload.narracao ||
    payload.text ||
    ""
  ).trim();
}

function titleFromPayload(payload) {
  return String(payload.titulo || payload.title || payload.tema || "Roteiro Syntax").trim();
}

function writeInboxFiles(payload, config) {
  const scriptText = scriptTextFromPayload(payload);
  if (!scriptText) {
    throw new Error("Payload do Syntax sem roteiro/script_text.");
  }
  const title = titleFromPayload(payload);
  const stamp = new Date().toISOString().replace(/[-:]/g, "").replace(/\..+$/, "Z");
  const suffix = slugify(title);
  fs.mkdirSync(config.inboxDir, {recursive: true});
  const scriptFile = path.join(config.inboxDir, `${stamp}_${suffix}.txt`);
  const metaFile = path.join(config.inboxDir, `${stamp}_${suffix}.syntax_meta.json`);
  fs.writeFileSync(scriptFile, scriptText, "utf8");
  fs.writeFileSync(metaFile, JSON.stringify({
    received_at: new Date().toISOString(),
    title,
    pipeline_item_id: payload.pipeline_item_id || null,
    canal_pasta: payload.canal_pasta || payload.channel || payload.canal || null,
    ciclo: payload.ciclo || null,
    numero_video: payload.numero_video || null,
    batch: payload.batch || null,
    // Ajustes de render resolvidos pelo Syntax (canal > automacao > default).
    // Viajam com o JOB, entao o que ja esta na fila nao muda no meio do caminho.
    // typeof [] === "object" em JS -- sem o !Array.isArray, um array escaparia pro
    // sidecar quebrando o contrato "objeto ou null" que run.py._render_do_meta espera.
    render: (payload && typeof payload.render === "object" && !Array.isArray(payload.render) && payload.render) || null,
    payload,
  }, null, 2), "utf8");
  return {scriptFile, metaFile, title};
}

function defaultEnqueueCommand(cmd, args, cwd) {
  return childProcess.spawnSync(cmd, args, {
    cwd,
    encoding: "utf8",
    windowsHide: true,
  });
}

function defaultSpawnProcess(cmd, args, opts) {
  return childProcess.spawn(cmd, args, {
    ...opts,
    // HERDA stdout/stderr do worker -> vai pro stdout DESTA bridge -> o Syntax
    // (que lê o stdout do processo da automação) mostra o progresso ao vivo.
    // Antes era "ignore" e o log da fábrica não aparecia na tela Automação.
    stdio: ["ignore", "inherit", "inherit"],
    windowsHide: true,
    detached: false,
  });
}

function createWorkerSupervisor(options = {}) {
  const config = {
    ...DEFAULT_CONFIG,
    ...options,
  };
  const spawnProcess = config.spawnProcess || defaultSpawnProcess;
  let proc = null;
  return {
    start() {
      if (!config.manageWorker) {
        return {started: false, reason: "disabled"};
      }
      if (proc && proc.exitCode == null && !proc.killed) {
        return {started: false, reason: "already_running", pid: proc.pid || null};
      }
      const args = [
        "-m",
        "auto_channel.worker",
        "--id",
        config.workerId || "w1",
        "--jobs-dir",
        config.jobsDir,
      ];
      const cwd = path.dirname(config.rootDir || PACKAGE_DIR);
      proc = spawnProcess(config.python || "python", args, {cwd});
      if (proc && typeof proc.on === "function") {
        proc.on("exit", () => {
          proc = null;
        });
      }
      return {started: true, pid: proc && proc.pid ? proc.pid : null};
    },
    status() {
      return {
        enabled: Boolean(config.manageWorker),
        running: Boolean(proc && proc.exitCode == null && !proc.killed),
        pid: proc && proc.pid ? proc.pid : null,
        worker_id: config.workerId || "w1",
      };
    },
    stop() {
      if (proc && typeof proc.kill === "function") {
        proc.kill();
        const pid = proc.pid || null;
        proc = null;
        return {stopped: true, pid};
      }
      return {stopped: false, reason: "not_running"};
    },
  };
}

function parseJobId(stdout) {
  const line = String(stdout || "").split(/\r?\n/).find((item) => item.trim());
  return line ? line.trim() : "";
}

function enqueueSyntaxPayload(payload, options = {}) {
  const config = {
    ...DEFAULT_CONFIG,
    ...options,
    channelMap: {...DEFAULT_CONFIG.channelMap, ...(options.channelMap || {})},
    extraArgs: Array.isArray(options.extraArgs) ? options.extraArgs : DEFAULT_CONFIG.extraArgs,
  };
  const channel = resolveChannel(payload, config);
  if (!channel) {
    const raw = payload.channel || payload.canal || payload.canal_pasta || payload.channel_name || "(vazio)";
    const available = Object.values(discoverChannelSlugs(config.channelsDir || DEFAULT_CONFIG.channelsDir));
    throw new Error(
      `Canal "${raw}" sem config em channels/. Crie channels/<slug>.json (com o campo ` +
      `"channel": "${raw}") ou ajuste o nome do canal no Syntax. Disponíveis: ` +
      `${[...new Set(available)].join(", ") || "(nenhum)"}.`
    );
  }
  const {scriptFile, metaFile, title} = writeInboxFiles(payload, config);
  const priority = Number.isFinite(Number(payload.priority)) ? Number(payload.priority) : 0;
  const args = [
    "-m",
    "auto_channel.enqueue",
    "--channel",
    channel,
    "--script-file",
    scriptFile,
    "--priority",
    String(priority),
    "--jobs-dir",
    config.jobsDir,
  ];
  if (config.extraArgs.length) {
    args.push("--args", config.extraArgs.join(" "));
  }
  const enqueueCommand = config.enqueueCommand || defaultEnqueueCommand;
  const cwd = path.dirname(config.rootDir || PACKAGE_DIR);
  const result = enqueueCommand(config.python || "python", args, cwd);
  if (result.status !== 0) {
    throw new Error(`Falha ao enfileirar no AutoChannel: ${result.stderr || result.stdout || result.status}`);
  }
  const jobId = parseJobId(result.stdout);
  const meta = JSON.parse(fs.readFileSync(metaFile, "utf8"));
  meta.channel = channel;
  meta.job_id = jobId;
  meta.script_file = scriptFile;
  fs.writeFileSync(metaFile, JSON.stringify(meta, null, 2), "utf8");
  return {
    ok: true,
    job_id: jobId,
    channel,
    title,
    script_file: scriptFile,
    meta_file: metaFile,
  };
}

function readJsonSafe(filePath) {
  try {
    return JSON.parse(fs.readFileSync(filePath, "utf8"));
  } catch (_err) {
    return null;
  }
}

function listState(jobsDir, state) {
  const dir = path.join(jobsDir, state);
  if (!fs.existsSync(dir)) {
    return [];
  }
  return fs.readdirSync(dir)
    .filter((name) => name.endsWith(".json"))
    .sort()
    .map((name) => readJsonSafe(path.join(dir, name)))
    .filter(Boolean);
}

function readQueueStatus(options = {}) {
  const jobsDir = options.jobsDir || DEFAULT_CONFIG.jobsDir;
  const pendingJobs = listState(jobsDir, "pending");
  const runningJobs = listState(jobsDir, "running");
  const doneJobs = listState(jobsDir, "done");
  const failedJobs = listState(jobsDir, "failed");
  return {
    ok: true,
    pending: pendingJobs.length,
    running: runningJobs.length,
    done: doneJobs.length,
    failed: failedJobs.length,
    current_render: runningJobs[0] || null,
    worker: options.workerSupervisor ? options.workerSupervisor.status() : null,
    jobs: {
      pending: pendingJobs,
      running: runningJobs,
      done: doneJobs.slice(0, 20),
      failed: failedJobs.slice(0, 20),
    },
  };
}

// O Syntax dispara o webhook do RENDERER (Chromium), que trata isto como
// requisicao cross-origin: antes do POST com `Content-Type: application/json`
// ele manda um preflight OPTIONS. Sem estes cabecalhos o navegador aborta antes
// de enviar e a tela mostra so "Failed to fetch" — sem nada chegar aqui, sem
// linha nenhuma no log. O BBB (src/webhook-server.js) sempre respondeu assim;
// a bridge nao, e por isso o envio falhava rodando o Syntax em desenvolvimento
// (origem http://localhost:5173, onde o Chromium e rigoroso).
//
// `*` e seguro aqui: o servidor so escuta em 127.0.0.1 e nao tem credencial.
const CORS_HEADERS = {
  "access-control-allow-origin": "*",
  "access-control-allow-methods": "POST, GET, OPTIONS",
  "access-control-allow-headers": "Content-Type",
  "access-control-max-age": "86400",
};

function sendJson(res, status, data) {
  const body = JSON.stringify(data);
  res.writeHead(status, {
    ...CORS_HEADERS,
    "content-type": "application/json; charset=utf-8",
    "content-length": Buffer.byteLength(body),
  });
  res.end(body);
}

function readRequestJson(req) {
  return new Promise((resolve, reject) => {
    let body = "";
    req.setEncoding("utf8");
    req.on("data", (chunk) => {
      body += chunk;
      if (body.length > 2_000_000) {
        reject(new Error("Payload muito grande."));
        req.destroy();
      }
    });
    req.on("end", () => {
      try {
        resolve(body ? JSON.parse(body) : {});
      } catch (err) {
        reject(err);
      }
    });
    req.on("error", reject);
  });
}

function createServer(config = loadConfig()) {
  const workerSupervisor = config.workerSupervisor || createWorkerSupervisor(config);
  const workerStart = workerSupervisor.start();
  if (workerStart.started) {
    console.log(`Worker AutoChannel iniciado pela bridge (pid=${workerStart.pid || "?"})`);
  }
  return http.createServer(async (req, res) => {
    const url = new URL(req.url, `http://${req.headers.host || "127.0.0.1"}`);
    try {
      // Preflight: responder ANTES de qualquer rota. Cai aqui inclusive para
      // caminho inexistente — o navegador so quer saber se pode mandar o POST.
      if (req.method === "OPTIONS") {
        res.writeHead(204, CORS_HEADERS);
        return res.end();
      }
      if (req.method === "GET" && url.pathname === "/health") {
        return sendJson(res, 200, {ok: true, service: "auto_channel_syntax_bridge"});
      }
      if (req.method === "GET" && url.pathname === "/status") {
        return sendJson(res, 200, readQueueStatus({...config, workerSupervisor}));
      }
      if (req.method === "POST" && url.pathname === "/webhook/roteiro") {
        const payload = await readRequestJson(req);
        const result = enqueueSyntaxPayload(payload, config);
        return sendJson(res, 200, result);
      }
      return sendJson(res, 404, {ok: false, error: "not_found"});
    } catch (err) {
      return sendJson(res, 400, {ok: false, error: err.message || String(err)});
    }
  });
}

function main() {
  const config = loadConfig();
  // Honra a porta injetada: PORT (manual) ou WEBHOOK_PORT (o Syntax injeta =entry.port).
  const portEnv = process.env.PORT || process.env.WEBHOOK_PORT;
  if (portEnv) {
    config.port = Number(portEnv);
  }
  const server = createServer(config);
  server.listen(config.port, config.host, () => {
    console.log(`AutoChannel Syntax bridge em http://${config.host}:${config.port}`);
  });
}

module.exports = {
  channelKey,
  createServer,
  createWorkerSupervisor,
  discoverChannelSlugs,
  enqueueSyntaxPayload,
  loadConfig,
  main,
  readQueueStatus,
  resolveChannel,
  scriptTextFromPayload,
  slugify,
};

if (require.main === module) {
  main();
}
