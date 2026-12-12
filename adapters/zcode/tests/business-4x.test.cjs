"use strict";

// Bundle 4.x: o resolver de project token passa a usar o business token do cache do
// worker (businessToken4x) em vez do token guardado, que na base do worker é o oauth.
const assert = require("node:assert/strict");
const path = require("node:path");
const { test } = require("node:test");

const auth = require(path.join(__dirname, "..", "auth", "zai-session.cjs"));
const launcher = require(path.join(__dirname, "..", "auth", "launch.cjs"));

const OAUTH = "synthetic-oauth";
const BUSINESS = "synthetic-business";

class FakeStore {
  constructor() {
    this.values = new Map();
  }
  async load(key) {
    return this.values.has(key) ? this.values.get(key) : null;
  }
  async save(key, value) {
    this.values.set(key, value);
  }
  async saveIfValue(key, expected, value) {
    const current = this.values.has(key) ? this.values.get(key) : null;
    if (current !== expected) return false;
    this.values.set(key, value);
    return true;
  }
  async deleteIfValue(key, expected) {
    if (this.values.get(key) !== expected) return false;
    this.values.delete(key);
    return true;
  }
}

// Forma mínima do bundle 4.x: as marcas de NATIVE_BUSINESS, rejeição e resolver.
const LOGIN_FN = "async function Lgn(e,t,n){try{n?.throwIfAborted();let o=await Req(e,`${ORIG}/api/auth/z/login`,{method:\"POST\",token:t});return o}catch{n?.throwIfAborted()}throw new Error(\"project_token_login_failed\")}";
const CLIENT = "const n={resolve:(_input,request)=>request(),invalidate:async()=>{},wasRejected:()=>true}; function ekt(e){let c=new Vve({request:(i,a)=>Req(e.httpClient,i,a),observe:e.observe,locationStore:e.locationStore});" +
  "return (i)=>run(()=>c.resolve({origin:i.family===\"zai\"?ORIG:other(env),family:i.family,loginToken:i.accessToken,accountId:i.family}))}";
const REJECTION = "async function retry(token,e){const v={business:{token}};if(n.wasRejected&&n.wasRejected(v.business)){n.invalidate(v.business)}}";
const MARK = "const KEY=\"project-key-location:v1:\";";
const SYNTH = [MARK, LOGIN_FN, CLIENT, REJECTION].join("\n");

function loadPatched(source, { exchange, helper = auth }) {
  const seen = { logins: [], tokens: [] };
  const sandbox = {
    ORIG: "https://origin.invalid",
    env: {},
    other: () => "https://other.invalid",
    run: (fn) => fn(),
    Req: async (_client, _url, init) => {
      seen.logins.push(init.token);
      return exchange(init.token);
    },
    Vve: class {
      async resolve(input) {
        seen.tokens.push(input.loginToken);
        return input.loginToken;
      }
    },
  };
  globalThis.__zcodeAuthSessionCandidate = helper;
  const factory = new Function(...Object.keys(sandbox), `${source}\nreturn { ekt, retry };`);
  return { ...factory(...Object.values(sandbox)), seen };
}

test("businessToken4x usa o business do cache sem nova troca", async () => {
  const store = new FakeStore();
  let calls = 0;
  const login = async () => {
    calls += 1;
    return BUSINESS;
  };
  assert.equal(await auth.businessToken4x(OAUTH, store, login), BUSINESS);
  assert.equal(await auth.businessToken4x(OAUTH, store, login), BUSINESS);
  assert.equal(calls, 1);
  assert.ok(store.values.has(auth.STORAGE_KEY));
});

test("businessToken4x troca novamente depois que uma rejeição invalida o cache por CAS", async () => {
  const store = new FakeStore();
  let calls = 0;
  const login = async () => `${BUSINESS}-${++calls}`;
  assert.equal(await auth.businessToken4x(OAUTH, store, login), `${BUSINESS}-1`);
  assert.equal(await auth.invalidateBusinessByToken(`${BUSINESS}-1`, store), true);
  assert.equal(await auth.businessToken4x(OAUTH, store, login), `${BUSINESS}-2`);
  assert.equal(calls, 2);
});

test("businessToken4x devolve o próprio token quando a troca falha", async () => {
  const store = new FakeStore();
  const token = await auth.businessToken4x(BUSINESS, store, async () => {
    throw new Error("project_token_login_failed");
  });
  assert.equal(token, BUSINESS);
  assert.equal(store.values.size, 0);
});

test("businessToken4x preserva o token para chamadas simultâneas recusadas", async () => {
  const store = new FakeStore();
  let calls = 0;
  let finishLogin;
  const loginPending = new Promise((resolve) => { finishLogin = resolve; });
  const login = async () => {
    calls += 1;
    await loginPending;
    throw new Error("project_token_login_failed");
  };
  const first = auth.businessToken4x(OAUTH, store, login);
  const second = auth.businessToken4x(OAUTH, store, login);
  finishLogin();
  assert.deepEqual(await Promise.all([first, second]), [OAUTH, OAUTH]);
  assert.equal(calls, 1);
  assert.equal(store.values.size, 0);
});

test("businessToken4x devolve o próprio token com resposta vazia ou token vazio", async () => {
  assert.equal(await auth.businessToken4x(OAUTH, new FakeStore(), async () => ""), OAUTH);
  assert.equal(await auth.businessToken4x("", new FakeStore(), async () => BUSINESS), "");
});

test("business4x rejeita pelo bundle, invalida por CAS e troca novamente", async () => {
  const patched = launcher.business4x(SYNTH);
  assert.equal(typeof patched, "string");
  assert.match(patched, /invalidateBusinessByToken\(v\.business\.token,e\.locationStore\)/);
  const store = new FakeStore();
  let calls = 0;
  const { ekt, retry, seen } = loadPatched(patched, {
    exchange: () => `${BUSINESS}-${++calls}`,
  });
  const resolve = ekt({ httpClient: {}, locationStore: store });
  assert.equal(await resolve({ family: "zai", accessToken: OAUTH }), `${BUSINESS}-1`);
  assert.deepEqual(seen.logins, [OAUTH]);
  await retry(`${BUSINESS}-1`, { locationStore: store });
  assert.equal(store.values.has(auth.STORAGE_KEY), false);
  assert.equal(await resolve({ family: "zai", accessToken: OAUTH }), `${BUSINESS}-2`);
  assert.deepEqual(seen.logins, [OAUTH, OAUTH]);
  assert.equal(calls, 2);
  assert.equal(await resolve({ family: "bigmodel", accessToken: "synthetic-other" }), "synthetic-other");
  assert.deepEqual(seen.logins, [OAUTH, OAUTH]);
});

test("business4x mantém o token nativo quando a troca é recusada", async () => {
  const { ekt, seen } = loadPatched(launcher.business4x(SYNTH), {
    exchange: () => {
      throw new Error("401");
    },
  });
  const resolve = ekt({ httpClient: {}, locationStore: new FakeStore() });
  assert.equal(await resolve({ family: "zai", accessToken: BUSINESS }), BUSINESS);
  assert.deepEqual(seen.tokens, [BUSINESS]);
});

test("business4x exige resolver e função de login únicos", () => {
  assert.equal(launcher.business4x([MARK, LOGIN_FN].join("\n")), null);
  assert.equal(launcher.business4x([MARK, CLIENT].join("\n")), null);
  assert.equal(launcher.business4x([SYNTH, CLIENT].join("\n")), null);
  assert.equal(launcher.business4x([SYNTH, LOGIN_FN].join("\n")), null);
});

test("patchSource aplica o patch 4.x e acusa drift sem o resolver", () => {
  const needles = launcher.PATCHES.filter(([name]) => name !== "business invalidation")
    .map(([, needle]) => needle).join("\n");
  const patched = launcher.patchSource(`${needles}\n${SYNTH}`);
  assert.ok(patched.includes("businessToken4x"));
  assert.throws(
    () => launcher.patchSource(`${needles}\n${SYNTH.replace("loginToken:i.accessToken,", "loginToken:i.token,")}`),
    /^Error: auth launcher patch drift: business token 4\.x$/,
  );
});

test("patchSource não aplica o patch 4.x em bundle sem as marcas nativas", () => {
  const needles = launcher.PATCHES.map(([, needle]) => needle).join("\n");
  const patched = launcher.patchSource(`${needles}\n${LOGIN_FN}\n${CLIENT}`);
  assert.ok(!patched.includes("businessToken4x"));
  assert.ok(patched.includes("loginToken:i.accessToken,"));
});

test("businessToken4x propaga falha de armazenamento depois de troca bem-sucedida", async () => {
  const store = new FakeStore();
  store.saveIfValue = async () => {
    throw new Error("disk full");
  };
  await assert.rejects(auth.businessToken4x(OAUTH, store, async () => BUSINESS), /business_session_storage_failed/);
});

test("bundle 4.x sem função de login falha fechado como launcher incompatível", () => {
  assert.throws(() => launcher.patchSource([MARK, CLIENT].join("\n")), /^Error: auth launcher patch drift: business request$/);
});
