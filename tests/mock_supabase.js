// Stand-in for supabase-js in browser tests. One store per top window, shared by frames via window.top.
(function () {
  const top = window.top;
  if (!top.__MOCK) {
    top.__MOCK = {
      settings: top.__SEED ? { id: 'main', data: top.__SEED, updated_at: '2026-12-09T00:00:00.000001+00:00', updated_by: 'seed' } : null,
      zones: top.__ZONES || [], rpc: [], writes: [], clients: 0, n: 1,
    };
  }
  const M = top.__MOCK;
  function run(q) {
    if (q.table === 'fertigation_settings') {
      if (q.op === 'select') return { data: q.single ? (M.settings ? { data: M.settings.data, updated_at: M.settings.updated_at } : null) : (M.settings ? [M.settings] : []), error: null };
      if (q.op === 'update') {
        const at = q.filters.find(f => f[0] === 'updated_at');
        if (!M.settings || (at && at[1] !== M.settings.updated_at)) return { data: [], error: null };
        M.settings = { ...M.settings, ...JSON.parse(JSON.stringify(q.payload)), updated_at: '2026-12-09T0' + (M.n++) + ':00:00.5+00:00' };
        M.writes.push('update'); return { data: [{ updated_at: M.settings.updated_at }], error: null };
      }
      if (q.op === 'upsert') {
        M.settings = { ...JSON.parse(JSON.stringify(q.payload)), updated_at: '2026-12-09T0' + (M.n++) + ':30:00.5+00:00' };
        M.writes.push('upsert'); return { data: [{ updated_at: M.settings.updated_at }], error: null };
      }
    }
    if (q.table === 'irrigation_zones' && q.op === 'select') return { data: M.zones, error: null };
    if (q.table === 'irrigation_zones' && q.op === 'update') {
      const id = (q.filters.find(f => f[0] === 'id') || [])[1], z = M.zones.find(z => z.id === id);
      if (z) Object.assign(z, JSON.parse(JSON.stringify(q.payload)));
      M.writes.push('zone'); return { data: z ? [z] : [], error: null };
    }
    const T = top.__TABLES && top.__TABLES[q.table];
    if (T && q.table === 'irrigation_run_water') {   // read a page at a time, newest first
      const at = r => r['Started at'];
      return { data: T.filter(r => !q.before || at(r) < q.before).sort((a, b) => at(b).localeCompare(at(a))).slice(0, q.max), error: null };
    }
    if (T) {
      const id = (q.filters.find(f => f[0] === 'id') || [])[1];
      if (q.op === 'select') { const rows = (id ? T.filter(r => r.id === id) : T).filter(r => q.nulls.every(k => r[k] == null)); return { data: q.single ? (rows[0] || null) : rows, error: null }; }
      if (q.op === 'update') { T.filter(r => r.id === id).forEach(r => Object.assign(r, JSON.parse(JSON.stringify(q.payload)))); M.writes.push(q.table); return { data: [], error: null }; }
      if (q.op === 'insert') { T.push({ id: 'new' + (M.n++), 'Created at': new Date(Date.now() + M.n).toISOString(), ...JSON.parse(JSON.stringify(q.payload)) }); M.writes.push(q.table); return { data: [], error: null }; }
      if (q.op === 'delete') { const i = T.findIndex(r => r.id === id); if (i >= 0) T.splice(i, 1); return { data: [], error: null }; }
    }
    return { data: q.single ? null : [], error: null };
  }
  function qb(table) {
    const q = { table, op: 'select', filters: [], nulls: [], single: false };
    const api = {
      select() { return api }, eq(k, v) { q.filters.push([k, v]); return api }, order() { return api }, limit(n) { q.max = n; return api },
      in() { return api }, neq() { return api }, gte() { return api }, lte() { return api }, gt() { return api }, lt(k, v) { q.before = v; return api }, is(k, v) { if (v === null) q.nulls.push(k.replace(/"/g, "")); return api }, not() { return api },
      maybeSingle() { q.single = true; return api }, single() { q.single = true; return api },
      update(p) { q.op = 'update'; q.payload = p; return api }, upsert(p) { q.op = 'upsert'; q.payload = p; return api },
      insert(p) { q.op = 'insert'; q.payload = p; return api }, delete() { q.op = 'delete'; return api },
      then(res, rej) { return Promise.resolve(run(q)).then(res, rej) },
    };
    return api;
  }
  window.supabase = {
    createClient() {
      M.clients++;
      return {
        from: qb,
        rpc(fn, args) {
          M.rpc.push({ fn, args: JSON.parse(JSON.stringify(args || {})) });
          if (fn === 'fertigation_log_check') return Promise.resolve({ data: (args.p.products || []).map(v => ({ k: 'found', v })), error: null });
          if (fn === 'log_fertigation') return Promise.resolve({ data: { apps: 1, beds: 24, items: args.p.items.length, id: 'x' }, error: null });
          return Promise.resolve({ data: null, error: null });
        },
        auth: {
          getSession: async () => ({ data: { session: top.__NOSESSION ? null : { user: { id: 'u1' }, access_token: 't' } } }),
          onAuthStateChange() { return { data: { subscription: { unsubscribe() {} } } } },
          signInWithPassword: async () => ({ error: null }), signOut: async () => ({ error: null }),
        },
        channel() { const c = { on() { return c }, subscribe() { return c } }; return c },
        removeChannel() {},
      };
    },
  };
})();
