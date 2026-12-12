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
  window.RB_PLOTS = { PB_LIST, TAGS, GROUPS, area, heads, headsOn, blank, OWNED, takeOwned };
})();
