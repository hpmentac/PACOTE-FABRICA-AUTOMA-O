const assert = require("node:assert/strict");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const test = require("node:test");

const bridge = require("./webhook-bridge");

function tmpRoot() {
  return fs.mkdtempSync(path.join(os.tmpdir(), "auto-channel-bridge-"));
}

test("enqueueSyntaxPayload writes script and calls auto_channel enqueue", () => {
  const root = tmpRoot();
  const calls = [];
  const payload = {
    titulo: "A Costureira e o Corpete da Sinha",
    roteiro: "Primeiro paragrafo.\n\nSegundo paragrafo.",
    canal_pasta: "Ecos da Senzala",
    pipeline_item_id: "card-123",
    ciclo: "C1",
    numero_video: 7,
    batch: "lote-a",
  };

  const result = bridge.enqueueSyntaxPayload(payload, {
    rootDir: root,
    inboxDir: path.join(root, "runs", "_syntax_inbox"),
    jobsDir: path.join(root, "jobs"),
    python: "py-test",
    channelMap: {"Ecos da Senzala": "ecosdasenzala"},
    extraArgs: ["--no-overlays"],
    enqueueCommand: (cmd, args) => {
      calls.push({cmd, args});
      return {status: 0, stdout: "job-abc\njson=C:/jobs/job-abc.json\n", stderr: ""};
    },
  });

  assert.equal(result.ok, true);
  assert.equal(result.job_id, "job-abc");
  assert.equal(result.channel, "ecosdasenzala");
  assert.match(result.script_file, /a_costureira_e_o_corpete_da_sinha\.txt$/);
  assert.equal(fs.readFileSync(result.script_file, "utf8"), payload.roteiro);
  assert.equal(JSON.parse(fs.readFileSync(result.meta_file, "utf8")).pipeline_item_id, "card-123");
  assert.equal(calls.length, 1);
  assert.equal(calls[0].cmd, "py-test");
  assert.deepEqual(calls[0].args.slice(0, 5), [
    "-m",
    "auto_channel.enqueue",
    "--channel",
    "ecosdasenzala",
    "--script-file",
  ]);
  assert.ok(calls[0].args.includes("--jobs-dir"));
  assert.ok(calls[0].args.includes("--no-overlays"));
});

test("enqueueSyntaxPayload rejects payload without script text", () => {
  assert.throws(
    () => bridge.enqueueSyntaxPayload({titulo: "Sem roteiro", canal_pasta: "Ecos da Senzala"}, {
      rootDir: tmpRoot(),
      channelMap: {"Ecos da Senzala": "ecosdasenzala"},
      enqueueCommand: () => ({status: 0, stdout: "job\n", stderr: ""}),
    }),
    /roteiro/
  );
});

function seedChannels(root, entries) {
  const chDir = path.join(root, "channels");
  fs.mkdirSync(chDir, {recursive: true});
  for (const [file, cfg] of Object.entries(entries)) {
    fs.writeFileSync(path.join(chDir, file), JSON.stringify(cfg));
  }
  return chDir;
}

test("discoverChannelSlugs mapeia nome+slug e canonico vence colisao", () => {
  const chDir = seedChannels(tmpRoot(), {
    "ecosdasenzala.json": {channel: "Ecos da Senzala", slug: "ecosdasenzala"},
    "fatos_mecanicos.json": {channel: "Fatos Mecanicos", slug: "fatos_mecanicos"},
    "fatos_mecanicos_test.json": {channel: "Fatos Mecanicos", slug: "fatos_mecanicos_test"},
  });
  const map = bridge.discoverChannelSlugs(chDir);
  assert.equal(map[bridge.channelKey("Ecos da Senzala")], "ecosdasenzala");
  assert.equal(map[bridge.channelKey("ecosdasenzala")], "ecosdasenzala");
  // "Fatos Mecanicos" colide (3 arquivos) -> slug canonico vence a variante _test
  assert.equal(map[bridge.channelKey("Fatos Mecanicos")], "fatos_mecanicos");
});

test("resolveChannel auto-descobre por nome tolerante (sem channelMap manual)", () => {
  const chDir = seedChannels(tmpRoot(), {
    "ecosdasenzala.json": {channel: "Ecos da Senzala", slug: "ecosdasenzala"},
  });
  const cfg = {channelsDir: chDir, channelMap: {}};
  assert.equal(bridge.resolveChannel({canal: "Ecos da Senzala"}, cfg), "ecosdasenzala");
  assert.equal(bridge.resolveChannel({canal: "ecosdasenzala"}, cfg), "ecosdasenzala");
  // desconhecido -> "" (o caller erra claro, nunca faz video errado)
  assert.equal(bridge.resolveChannel({canal: "Canal Inexistente"}, cfg), "");
});

test("enqueueSyntaxPayload recusa canal sem config com erro claro", () => {
  const root = tmpRoot();
  const chDir = seedChannels(root, {
    "ecosdasenzala.json": {channel: "Ecos da Senzala", slug: "ecosdasenzala"},
  });
  assert.throws(
    () => bridge.enqueueSyntaxPayload(
      {roteiro: "texto", canal: "Canal Que Nao Existe"},
      {rootDir: root, channelsDir: chDir, channelMap: {}, enqueueCommand: () => ({status: 0, stdout: "j\n"})}
    ),
    /sem config/
  );
});

test("readQueueStatus summarizes file based queue", () => {
  const root = tmpRoot();
  const jobsDir = path.join(root, "jobs");
  for (const state of ["pending", "running", "done", "failed"]) {
    fs.mkdirSync(path.join(jobsDir, state), {recursive: true});
  }
  fs.writeFileSync(path.join(jobsDir, "pending", "99-a.json"), JSON.stringify({job_id: "a"}));
  fs.writeFileSync(path.join(jobsDir, "running", "99-b.json"), JSON.stringify({job_id: "b"}));

  const status = bridge.readQueueStatus({jobsDir});

  assert.equal(status.pending, 1);
  assert.equal(status.running, 1);
  assert.equal(status.done, 0);
  assert.equal(status.failed, 0);
  assert.equal(status.current_render.job_id, "b");
});

test("createWorkerSupervisor starts a single safe worker", () => {
  const root = tmpRoot();
  const spawned = [];
  const supervisor = bridge.createWorkerSupervisor({
    rootDir: root,
    jobsDir: path.join(root, "jobs"),
    python: "py-test",
    manageWorker: true,
    workerId: "w1",
    spawnProcess: (cmd, args, opts) => {
      spawned.push({cmd, args, opts});
      return {
        pid: 4242,
        on: () => {},
        kill: () => {},
      };
    },
  });

  const result = supervisor.start();

  assert.equal(result.started, true);
  assert.equal(result.pid, 4242);
  assert.equal(spawned.length, 1);
  assert.equal(spawned[0].cmd, "py-test");
  assert.deepEqual(spawned[0].args.slice(0, 4), [
    "-m",
    "auto_channel.worker",
    "--id",
    "w1",
  ]);
  assert.ok(spawned[0].args.includes("--jobs-dir"));
  assert.equal(spawned[0].opts.cwd, path.dirname(root));
});

test("createWorkerSupervisor is disabled unless configured", () => {
  const supervisor = bridge.createWorkerSupervisor({
    rootDir: tmpRoot(),
    manageWorker: false,
    spawnProcess: () => {
      throw new Error("should not spawn");
    },
  });

  assert.deepEqual(supervisor.start(), {started: false, reason: "disabled"});
});
