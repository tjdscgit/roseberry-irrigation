// Shared by the irrigation app (index.html, Zones → Edit) and the Fertigation tab (fertigation.html).
// A "plot" is one of the mixer's blocks or tunnels (fertigation_settings.data.areas). Its layout
// (beds, laterals, tape, Planner block, crop rules) is edited on the Zones tab only; the mixer reads it.
(function () {
  const PB_LIST = ['AB', 'Back Paddock A', 'Back Paddock B', 'Back Paddock C', 'C', 'D', 'E', 'F', 'G', 'GH-1', 'GH-2', 'GH-3', 'GH-4', 'GH-5', 'H', 'I'];
  const TAGS = { noN: 'Watch nitrogen', noP: 'Watch phosphorus', noBoron: 'Recent boron applied', halfBoron: 'Under a roof (boron builds up)', pShort: 'P-short' };
  const GROUPS = ['Field — wobblers', 'Back Paddock', 'Tunnels — drip'];
  const n = v => Number(v) || 0;
  // Whole-plot area in m²: overhead = beds × length × bed-and-path pitch; drip = bed area only.
  const area = a => a.type === 'drip' ? n(a.beds) * n(a.bedWidth) * n(a.bedLen) : n(a.beds) * n(a.bedLen) * n(a.pitch);
  const heads = a => (a.laterals || []).reduce((t, l) => t + n(l.heads), 0);
  const headsOn = a => (a.laterals || []).reduce((t, l) => t + (l.on ? n(l.heads) : 0), 0);
  const blank = (type, zoneId) => {
    const id = 'X' + Date.now().toString(36);
    return type === 'drip'
      ? { id, name: 'New tunnel', zoneId: zoneId || '', zone: '', supply: '', group: 'Tunnels — drip', type: 'drip', beds: 6, bedLen: 20, bedWidth: .75, linesPerBed: 4, tapeLph100: 340, flowSrc: '', nozzle: '', draw: null, tags: ['halfBoron'], notes: '', plannerBlock: '', plannerBeds: '' }
      : { id, name: 'New block', zoneId: zoneId || '', zone: '', supply: '', group: 'Field — wobblers', type: 'overhead', beds: 20, bedLen: 15, pitch: 1.1, laterals: [1, 2, 3].map(k => ({ name: 'Lateral ' + k, heads: 3, on: true })), flow: null, flowBar: null, flowHeads: null, flowSrc: '', nozzle: '', psiIn: null, psiOut: null, draw: null, tags: [], notes: '', plannerBlock: '', plannerBeds: '' };
  };
  // Settings the Zones tab owns inside fertigation_settings. The mixer never overwrites these from an old copy.
  const OWNED = ['areas', 'nozzles', 'injectors'];
  const takeOwned = (mine, theirs) => {
    const out = { ...mine };
    for (const k of OWNED) if (theirs && theirs[k]) out[k] = theirs[k];
    if (theirs?.injector?.active) out.injector = { ...(mine.injector || {}), active: theirs.injector.active };
    return out;
  };
  // What a mainline-shut reading says about the mainline valve. With the mainline shut, all the zone's water goes
  // through the venturi, so in − out is the biggest drop you can get. Opening the mainline lets water bypass the
  // venturi: the drop shrinks and the out gauge rises (better pressure at the heads). A drop of 13 psi or less doesn't
  // draw and about 18 draws 1.0–1.3 L/min (shed tests, Dec 2026), so open it only while ~19 psi of drop is left.
  // estIn: the inlet worked out from the pump setting, used when the in gauge was pegged at its 50 psi top.
  const GAUGE_MAX = 50, DROP_KEEP = 19, DROP_MIN = 13;
  const shutAdvice = (inPsi, outPsi, estIn) => {
    if (inPsi == null || outPsi == null || inPsi === '' || outPsi === '') return null;
    let i = Number(inPsi), o = Number(outPsi), guess = false;
    if (i === GAUGE_MAX && estIn > i) { i = Math.round(estIn); guess = true; }
    const drop = Math.round(i - o), note = guess ? `, taking the inlet as about ${i} psi from the pump setting because the in gauge stops at ${GAUGE_MAX}` : '';
    if (drop <= DROP_MIN) return { lvl: 'stop', drop, open: false, t: `Even with the mainline shut the drop was only ${drop} psi${note}, and ${DROP_MIN} or less doesn't draw. Opening it would make it worse: pair this with another plot or raise the pump setting.` };
    if (drop < DROP_KEEP + 3) return { lvl: 'ok', drop, open: false, t: `Keep the mainline fully shut. Shut, the drop is ${drop} psi${note}; opening it would shrink that and slow or stop the draw.` };
    const out = Math.round(i - DROP_KEEP);
    return { lvl: 'ok', drop, open: true, out, t: `Start with the mainline shut: out ${Math.round(o)} psi, a ${drop} psi drop${note}. Then open it slowly until the out gauge rises to about ${out} psi. That keeps about ${DROP_KEEP} psi of drop for the draw and gives the heads more pressure.` };
  };
  // Shed readings, newest first: by the day measured, then by when they were typed in.
  const newerFirst = (a, b) => String(b['Measured on'] || '').localeCompare(String(a['Measured on'] || '')) || String(b['Created at'] || '').localeCompare(String(a['Created at'] || ''));
  window.RB_PLOTS = { PB_LIST, TAGS, GROUPS, area, heads, headsOn, blank, OWNED, takeOwned, shutAdvice, newerFirst };
})();
