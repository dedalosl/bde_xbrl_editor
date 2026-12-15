import { EntryPoint, ModuleFile, ReportingModule, Taxonomy } from './types';

interface DocumentEvidence {
  contentLength: number;
  lastModified: string;
  codes: string[];
  editions: string[];
}

export interface ContentIndex {
  entries: Record<string, string[]>;
  documents: Record<string, DocumentEvidence>;
}

export const bundledContent: ContentIndex = require('../data/reportingContent.json');

// An edition is part of the identity. Never collapse 4.2 and 4.4 or drop years.
function edition(value: string): string {
  return value.toLowerCase().replace(/^(?:eba[_-]|es_)/, '').replace(/[ _-]+/g, '-').replace(/^resol-(?=\d)/, 'res-');
}

function names(t: Taxonomy): string[] {
  return Array.from(t.name.matchAll(/\(([\w. -]+)\)/g), m => edition(m[1]));
}

function sameRevision(file: ModuleFile, evidence: DocumentEvidence): boolean {
  return !!file.lastModified && file.contentLength === evidence.contentLength &&
    Math.abs(Date.parse(file.lastModified) - Date.parse(evidence.lastModified)) <= 2000;
}

// A document can refer to a whole family (R 06.00) backed by several
// rendering tables (R_06.00.a, R_06.00.b). Never truncate numeric segments.
function owners(entries: EntryPoint[], index: ContentIndex): Map<string, Set<string>> {
  const result = new Map<string, Set<string>>();
  for (const ep of entries) {
    for (let code of index.entries[ep.url] ?? []) {
      while (true) {
        if (!result.has(code)) result.set(code, new Set());
        result.get(code)!.add(ep.url);
        if (!/\.[A-Z]$/.test(code)) break;
        code = code.slice(0, -2);
      }
    }
  }
  return result;
}

function match(t: Taxonomy, file: ModuleFile, index: ContentIndex, byCode: Map<string, Set<string>>) {
  const doc = index.documents[file.url];
  if (!doc || !sameRevision(file, doc)) return;
  const editions = doc.editions.map(edition);
  if (editions.length && !editions.every(id => names(t).includes(id))) {
    file.contentReview = 'edition';
    file.contentEdition = editions.join(', ');
    return;
  }
  const matches = new Map<string, string[]>();
  for (const code of doc.codes) {
    // The COREP cover is shared even if a scrape only found a single XSD.
    if (code === 'C_00.01') continue;
    const urls = byCode.get(code);
    if (!urls) continue;
    // Some BdE cards list both HTTP and HTTPS for the same XSD.
    const paths = new Set([...urls].map(url => url.replace(/^http:\/\/www\.bde\.es\//, 'https://www.bde.es/')));
    if (paths.size !== 1) continue;
    for (const url of urls) {
      if (!matches.has(url)) matches.set(url, []);
      matches.get(url)!.push(code);
    }
  }
  if (!matches.size) {
    if (doc.codes.some(code => byCode.has(code))) file.contentReview = 'ambiguous';
    else if (doc.codes.length && byCode.size) file.contentReview = 'unmatched';
    return;
  }
  // Existing reviewed scopes are authoritative. Validation books frequently
  // mention other modules as operands, so don't expand a reviewed assignment.
  const pinned = file.entryPointUrls ?? [];
  const urls = pinned.length ? pinned : t.entryPoints.map(ep => ep.url);
  const supported = [...new Set(urls.filter(url => matches.has(url)))];
  if (!supported.length) {
    file.contentReview = 'scope';
    return;
  }
  if (!pinned.length) file.entryPointUrls = supported;
  file.matchedStateCodes = [...new Set(supported.flatMap(url => matches.get(url)!))];
  if (supported.length < pinned.length) file.contentReview = 'partial';
}

export function applyReportingContent(
  taxonomies: Taxonomy[], modules: ReportingModule[], isProtected: (t: Taxonomy) => boolean,
  index: ContentIndex = bundledContent
): void {
  const claimed = new Set(taxonomies.flatMap(t => t.reportingFiles?.map(f => f.url) ?? []));
  const candidates = new Map<string, Taxonomy[]>();
  const lookup = new Map<Taxonomy, Map<string, Set<string>>>();
  for (const t of taxonomies) {
    const byCode = owners(t.entryPoints, index);
    lookup.set(t, byCode);
    for (const name of names(t)) {
      if (!candidates.has(name)) candidates.set(name, []);
      candidates.get(name)!.push(t);
    }
    t.reportingFiles = (t.reportingFiles ?? []).map(original => {
      // Module files can be shared by different taxonomy editions.
      const file = { ...original };
      match(t, file, index, byCode);
      return file;
    });
  }
  for (const page of modules) {
    for (const file of page.files) {
      if (claimed.has(file.url)) continue;
      const doc = index.documents[file.url];
      if (!doc || doc.editions.length !== 1 || !sameRevision(file, doc)) continue;
      const targets = candidates.get(edition(doc.editions[0]));
      if (targets?.length !== 1) continue;
      const t = targets[0];
      if (isProtected(t) || page.category !== t.category) continue;
      if (!page.sourceUrl.startsWith('https://www.bde.es/') || !file.url.startsWith('https://www.bde.es/f/')) continue;
      const version = edition(doc.editions[0]).match(/-(\d+\.\d+(?:\.\d+)?)$/)?.[1];
      if (version && t.entryPoints.some(ep => {
        const pathVersion = ep.url.match(/\/ebacrr_[a-z]+\/(\d+\.\d+(?:\.\d+)?)\/mod\//i)?.[1];
        return pathVersion && pathVersion !== version;
      })) continue;
      const enriched = { ...file, sourcePageUrl: page.sourceUrl };
      match(t, enriched, index, lookup.get(t)!);
      if (!enriched.matchedStateCodes?.length) continue;
      enriched.contentEdition = edition(doc.editions[0]);
      t.reportingFiles!.push(enriched);
      t.reportingModuleUrl ??= page.sourceUrl;
      t.hasReportingFileUpdates ||= !!file.isUpdatedSinceLastCheck;
      claimed.add(file.url);
    }
  }
}
