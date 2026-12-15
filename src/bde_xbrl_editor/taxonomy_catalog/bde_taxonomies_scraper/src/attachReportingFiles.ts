import { applyReportingContent, bundledContent, ContentIndex } from './reportingContent';
import { ModuleFile, ReportingModule, Taxonomy } from './types';

// null suppresses a known unrelated match when the correct module is unavailable.
export const reportingModuleOverrides = new Map<string, string | null>(
  Object.entries(require('../data/reportingModuleOverrides.json'))
);

type ReviewedFile = { url: string; contentLength: number; lastModified: string; labelPrefix?: string; standaloneLabel?: string };
const reviewedEditionFiles: Record<string, ReviewedFile[]> = require('../data/reportingEditionFiles.json');

type DocumentRule = { url: string; contentLength?: number; lastModified?: string };
type ReportingScope = {
  status: Taxonomy['status'];
  xsdRoot: string;
  pages: { url: string; entryPoints: string[]; files: DocumentRule[] }[];
};
const scopes = new Map<string, ReportingScope>(Object.entries(require('../data/reportingScopes.json')));
export const scopedPageUrls = new Set(
  [...scopes.values()].flatMap(scope => scope.pages.map(page => page.url))
);

function entryPath(url: string): string {
  try {
    const parsed = new URL(url);
    if (['https://www.bde.es', 'http://www.bde.es'].includes(parsed.origin)) return parsed.pathname;
  } catch {
    // Missing or malformed entry points are not evidence of an edition.
  }
  return '';
}

function scopeKey(taxonomy: Taxonomy): string | undefined {
  const keys = taxonomyKeys(taxonomy);
  const named = keys.find(key => scopes.has(key));
  if (named || keys.some(key => reportingModuleOverrides.has(key))) return named;
  // The BdE can rename a card. Require all its XSDs to identify one reviewed
  // edition, never just a shared basename such as solv_lr.xsd.
  const paths = taxonomy.entryPoints.map(ep => entryPath(ep.url));
  if (!paths.length) return undefined;
  const candidates = [...scopes].filter(([, scope]) =>
    paths.every(path => path.startsWith(scope.xsdRoot))
  );
  return candidates.length === 1 ? candidates[0][0] : undefined;
}

function matchesRevision(file: ModuleFile, rule: DocumentRule): boolean {
  if (rule.contentLength === undefined && rule.lastModified === undefined) return true;
  return file.contentLength === rule.contentLength && !!file.lastModified && !!rule.lastModified &&
    Math.abs(Date.parse(file.lastModified) - Date.parse(rule.lastModified)) <= 2000;
}

// One edition can use several pages, and one page can contain several editions.
// Both the XSD and the download must belong to the same reviewed scope.
function scopedFiles(
  taxonomy: Taxonomy, scope: ReportingScope, byPage: Map<string, ReportingModule>
): ModuleFile[] {
  if (taxonomy.status !== scope.status) return [];
  const entries = new Map<string, string>();
  for (const ep of taxonomy.entryPoints) {
    const path = entryPath(ep.url);
    if (!path.startsWith(scope.xsdRoot)) continue;
    const code = path.slice(scope.xsdRoot.length).match(/^([\w-]+)\.xsd$/i)?.[1];
    if (code) entries.set(code.toLowerCase(), ep.url);
  }
  const files = new Map<string, ModuleFile>();
  for (const page of scope.pages) {
    const module = byPage.get(page.url);
    const codes = page.entryPoints.filter(code => entries.has(code));
    if (!module || !codes.length) continue;
    const entryPointUrls = codes.map(code => entries.get(code)!);
    for (const rule of page.files) {
      const file = module.files.find(item => item.url === rule.url);
      if (!file || !matchesRevision(file, rule)) continue;
      const previous = files.get(file.url);
      if (previous) {
        previous.entryPointUrls = [...new Set([...previous.entryPointUrls!, ...entryPointUrls])];
        continue;
      }
      const prefix = scope.pages.length > 1 ? codes.join(' / ').toUpperCase() + ': ' : '';
      files.set(file.url, {
        ...file, label: prefix + file.label, sourcePageUrl: module.sourceUrl, entryPointUrls,
      });
    }
  }
  return [...files.values()];
}

// Only edition-pinned direct documents may bypass HTML module discovery.
const standaloneReportingFiles = new Map(
  Object.entries(reviewedEditionFiles).flatMap(([code, files]) => files.flatMap(file =>
    file.standaloneLabel && reportingModuleOverrides.get(code) === file.url &&
      file.url.startsWith('https://www.bde.es/f/')
      ? [[file.url, { code, label: file.standaloneLabel }] as const] : []
  ))
);

export function standaloneReportingFile(url: string) {
  return standaloneReportingFiles.get(url);
}

function taxonomyKeys(taxonomy: Taxonomy): string[] {
  return [
    `id:${taxonomy.id}`,
    ...Array.from(taxonomy.name.toLowerCase().matchAll(/\(([a-z0-9_.-]+)\)/g), match => match[1]),
  ];
}

// The XSD family is stronger evidence than shared words like reglamento or solv.
function reportingFamilyCompatible(taxonomy: Taxonomy, module: ReportingModule): boolean {
  const hints = new Set(taxonomy.entryPoints.flatMap(ep =>
    Array.from(ep.url.matchAll(/\/fws\/ebacrr_(res|rem)\//gi), match => match[1].toLowerCase())
  ));
  if (hints.size === 0) return true;
  if (hints.size > 1) return false;
  const path = new URL(module.sourceUrl, 'https://www.bde.es').pathname;
  return hints.has('res')
    ? /\/resoluci[oó]n(?:[/-]|$)/i.test(path)
    : /\/remuneraci[oó]n(?:[/-]|$)/i.test(path);
}

function filesForEdition(taxonomy: Taxonomy, module: ReportingModule): ReportingModule['files'] {
  const key = taxonomyKeys(taxonomy).find(code =>
    Object.prototype.hasOwnProperty.call(reviewedEditionFiles, code)
  );
  if (!key) return [...module.files];
  const reviewed = new Map(reviewedEditionFiles[key].map(file => [file.url, file]));
  return module.files.flatMap(file => {
    const expected = reviewed.get(file.url);
    // URLs can be reused for a different edition. If the published revision
    // changes or metadata cannot be verified, require a fresh review.
    if (!expected || !matchesRevision(file, expected)) {
      return [];
    }
    return [expected.labelPrefix ? { ...file, label: `${expected.labelPrefix}: ${file.label}` } : file];
  });
}

const HISTORIC_URL_PATTERN =
  /historico|no-vigente|no-vigentes|archivo|obsoleto|impresos-no-vigentes|versiones-anteriores/;
const VIGENTE_PATH_PATTERN =
  /informacion-a-remitir|base-consolidada|impresos-vigentes|informacion-tipos-interes/;

const GENERIC_TOKENS = new Set([
  'estados',
  'relativos',
  'informacion',
  'estadisticas',
  'estadisticos',
  'requerimientos',
  'union',
  'economica',
  'monetaria',
  'para',
  'sobre',
  'bce',
  'bde',
  'entidades',
  'credito',
  'remitir',
]);

function normalize(text: string): string {
  return text
    .toLowerCase()
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .replace(/[^a-z0-9]+/g, ' ');
}

function slugify(text: string): string {
  return text
    .toLowerCase()
    .normalize('NFD')
    .replace(/[\u0300-\u036f]/g, '')
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-|-$/g, '');
}

function isHistoricModuleUrl(url: string): boolean {
  return HISTORIC_URL_PATTERN.test(url.toLowerCase());
}

function isVigenteModuleUrl(url: string): boolean {
  const lower = url.toLowerCase();
  return VIGENTE_PATH_PATTERN.test(lower) && !isHistoricModuleUrl(lower);
}

function extractTaxonomyCode(taxonomy: Taxonomy): string | null {
  const match = taxonomy.name.match(/\(([A-Za-z0-9_.\-]+)\)/);
  return match ? match[1].toLowerCase() : null;
}

function taxonomyCodeMatchesUrl(code: string, url: string): boolean {
  const codeSlug = slugify(code);
  let pathSlug = slugify(url);
  try {
    pathSlug = slugify(new URL(url, 'https://www.bde.es').pathname);
  } catch {
    // use full url slug fallback
  }
  if (codeSlug.length >= 4 && pathSlug.includes(codeSlug)) return true;

  const compactCode = code.replace(/[^a-z0-9]/gi, '').toLowerCase();
  const compactUrl = url.replace(/[^a-z0-9]/gi, '').toLowerCase();
  return compactCode.length >= 6 && compactUrl.includes(compactCode);
}

function extractTaxonomyTokens(taxonomy: Taxonomy): string[] {
  const tokens = new Set<string>();
  const name = taxonomy.name;

  const paren = name.match(/\(([^)]+)\)/);
  if (paren) {
    paren[1]
      .split(/[\s_\-/]+/)
      .filter((t) => t.length >= 2)
      .forEach((t) => tokens.add(t.toLowerCase()));
  }

  const leading = name.match(/^([A-Za-z][A-Za-z0-9_-]*)/);
  if (leading && leading[1].length >= 3) {
    tokens.add(leading[1].toLowerCase());
  }

  name
    .split(/[\s(,]+/)
    .map((w) => w.replace(/[^a-z0-9_-]/gi, ''))
    .filter((w) => w.length >= 4 && !GENERIC_TOKENS.has(w.toLowerCase()))
    .forEach((w) => tokens.add(w.toLowerCase()));

  return Array.from(tokens);
}

function extractEntryPointPathHints(taxonomy: Taxonomy): string[] {
  const hints = new Set<string>();
  for (const ep of taxonomy.entryPoints) {
    const combined = `${ep.name} ${ep.url}`.toLowerCase();
    const mirYear = combined.match(/\/mir\/(\d{4})/);
    if (mirYear) {
      hints.add(`mir-${mirYear[1]}`);
      hints.add('mir');
    }
    const fws = combined.match(/\/fws\/([a-z0-9_-]+)/i);
    if (fws) hints.add(fws[1].toLowerCase());
    const finrep = combined.match(/finrep/i);
    if (finrep) hints.add('finrep');
    const solv = combined.match(/solv/i);
    if (solv) hints.add('solv');
  }
  return Array.from(hints);
}

function moduleSearchText(module: ReportingModule): string {
  return normalize(`${module.name} ${module.section || ''} ${module.sourceUrl} ${module.id}`);
}

function statusCompatible(taxonomy: Taxonomy, module: ReportingModule): boolean {
  const moduleUrl = module.sourceUrl.toLowerCase();
  const historic = isHistoricModuleUrl(moduleUrl);

  if (taxonomy.status === 'vigente' && historic) return false;
  if (taxonomy.status === 'no-vigente' && isVigenteModuleUrl(moduleUrl) && !historic) {
    return false;
  }
  return true;
}

function matchScore(taxonomy: Taxonomy, module: ReportingModule): number {
  // A page verified for specific XSDs must not leak into unrelated cards via title matches.
  if (standaloneReportingFile(module.sourceUrl) ||
      scopedPageUrls.has(module.sourceUrl.replace(/\/+$/, ''))) return 0;
  if (!statusCompatible(taxonomy, module) || !reportingFamilyCompatible(taxonomy, module)) return 0;

  const tokens = extractTaxonomyTokens(taxonomy);
  const haystack = moduleSearchText(module);
  const moduleUrl = module.sourceUrl.toLowerCase();
  const moduleSlug = slugify(moduleUrl);
  let score = 0;

  const code = extractTaxonomyCode(taxonomy);
  if (code && taxonomyCodeMatchesUrl(code, module.sourceUrl)) {
    score += 30;
  }

  for (const hint of extractEntryPointPathHints(taxonomy)) {
    const hintSlug = slugify(hint);
    if (hintSlug.length >= 3 && moduleSlug.includes(hintSlug)) {
      score += 12;
    }
  }

  for (const token of tokens) {
    const normalized = normalize(token);
    if (normalized.length < 3 || GENERIC_TOKENS.has(normalized.replace(/\s/g, ''))) {
      continue;
    }

    if (haystack.includes(normalized)) {
      score += normalized.length >= 6 ? 8 : 5;
    }

    const acronym = normalized.replace(/[^a-z]/g, '');
    if (acronym.length >= 4 && haystack.replace(/\s/g, '').includes(acronym)) {
      score += 6;
    }

    const slugToken = acronym.replace(/[^a-z0-9]/g, '');
    if (slugToken.length >= 4 && moduleSlug.includes(slugToken)) {
      score += 10;
    }
  }

  // Status and category only rank modules with a match on the taxonomy itself.
  if (score === 0) return 0;

  if (taxonomy.category && module.category === taxonomy.category) {
    score += 1;
  }

  if (taxonomy.status === 'vigente' && isVigenteModuleUrl(moduleUrl)) {
    score += 6;
  }

  if (taxonomy.status === 'no-vigente' && isHistoricModuleUrl(moduleUrl)) {
    score += 8;
  }

  return score;
}

const MIN_MATCH_SCORE = 6;

function preferModule(
  candidate: ReportingModule,
  current: ReportingModule,
  taxonomy: Taxonomy
): boolean {
  const candidateUrl = candidate.sourceUrl.toLowerCase();
  const currentUrl = current.sourceUrl.toLowerCase();
  const candidateHistoric = isHistoricModuleUrl(candidateUrl);
  const currentHistoric = isHistoricModuleUrl(currentUrl);

  if (taxonomy.status === 'vigente') {
    if (candidateHistoric !== currentHistoric) return !candidateHistoric;
  } else if (taxonomy.status === 'no-vigente') {
    if (candidateHistoric !== currentHistoric) return candidateHistoric;
  }

  if (candidate.files.length !== current.files.length) {
    return candidate.files.length > current.files.length;
  }
  return candidate.name.length < current.name.length;
}

function findReportingModule(
  taxonomy: Taxonomy,
  modules: ReportingModule[]
): ReportingModule | undefined {
  for (const code of taxonomyKeys(taxonomy)) {
    const overrideUrl = reportingModuleOverrides.get(code);
    if (overrideUrl !== undefined) {
      return overrideUrl === null ? undefined : modules.find((module) => module.sourceUrl.replace(/\/+$/, '') === overrideUrl);
    }
  }

  let bestModule: ReportingModule | undefined;
  let bestScore = 0;
  for (const module of modules) {
    const score = matchScore(taxonomy, module);
    if (score < MIN_MATCH_SCORE) continue;
    if (
      !bestModule ||
      score > bestScore ||
      (score === bestScore && preferModule(module, bestModule, taxonomy))
    ) {
      bestModule = module;
      bestScore = score;
    }
  }
  return bestModule;
}

export function attachReportingFiles(taxonomies: Taxonomy[], modules: ReportingModule[], index: ContentIndex = bundledContent): void {
  const byPage = new Map(modules.map(module => [module.sourceUrl.replace(/\/+$/, ''), module]));
  for (const taxonomy of taxonomies) {
    const key = scopeKey(taxonomy);
    if (key) {
      taxonomy.reportingScope = key;
      taxonomy.reportingFiles = scopedFiles(taxonomy, scopes.get(key)!, byPage);
      taxonomy.reportingModuleUrl = taxonomy.reportingFiles[0]?.sourcePageUrl;
    } else {
      delete taxonomy.reportingScope;
      const module = findReportingModule(taxonomy, modules);
      taxonomy.reportingFiles = module ? filesForEdition(taxonomy, module) : [];
      taxonomy.reportingModuleUrl = taxonomy.reportingFiles.length ? module?.sourceUrl : undefined;
    }
    taxonomy.hasReportingFileUpdates = taxonomy.reportingFiles.some(
      (file) => file.isUpdatedSinceLastCheck
    );
  }
  applyReportingContent(taxonomies, modules, t => {
    const scope = t.reportingScope && scopes.get(t.reportingScope);
    if (scope) {
      // Do not infer extra files for pinned revisions or a lookalike card.
      return scope.status !== t.status || !t.entryPoints.every(ep => entryPath(ep.url).startsWith(scope.xsdRoot))
        || scope.pages.some(page => page.files.some(rule => rule.lastModified || rule.contentLength));
    }
    // A null override blocks fuzzy title matching. An explicitly identified
    // edition with matching XSD locators can still recover a missing document.
    return taxonomyKeys(t).some(key =>
      !!reportingModuleOverrides.get(key) || Object.prototype.hasOwnProperty.call(reviewedEditionFiles, key)
    );
  }, index);
}
