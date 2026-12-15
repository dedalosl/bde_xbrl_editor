import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { attachReportingFiles } from './attachReportingFiles';
import { Taxonomy, TaxonomyData } from './types';

// A card-level link is not proof of coverage for every XSD on that card.
export function auditReporting(taxonomies: Taxonomy[]) {
  const active = taxonomies.filter(t => t.status === 'vigente');
  const activeFiles = new Set(active.flatMap(t => t.reportingFiles?.map(f => f.url) ?? []));
  const missing = [];
  const partial = [];
  const sharedWithActive = [];
  for (const t of taxonomies) {
    const files = t.reportingFiles ?? [];
    if (!files.length) {
      missing.push({ name: t.name, status: t.status, source: t.sourceUrl });
      continue;
    }
    if (t.reportingScope) {
      const covered = new Set(files.flatMap(f => f.entryPointUrls ?? []));
      const uncovered = t.entryPoints.map(ep => ep.url).filter(url => !covered.has(url));
      if (uncovered.length) partial.push({ name: t.name, uncovered });
    }
    // Sharing can be legitimate. Flag it for inspection, never delete it.
    if (t.status === 'no-vigente') {
      const urls = files.map(f => f.url).filter(url => activeFiles.has(url));
      if (urls.length) sharedWithActive.push({ name: t.name, urls });
    }
  }
  return {
    total: taxonomies.length,
    withDocuments: taxonomies.length - missing.length,
    active: active.length,
    activeWithDocuments: active.filter(t => t.reportingFiles?.length).length,
    distinctDocuments: new Set(taxonomies.flatMap(t => t.reportingFiles?.map(f => f.url) ?? [])).size,
    missing, partial, sharedWithActive,
  };
}

if (require.main === module) {
  const path = process.argv[2] || process.env.BDE_TAXONOMIES_OUTPUT_PATH ||
    join(__dirname, '..', 'data', 'taxonomies.json');
  const data: TaxonomyData = JSON.parse(readFileSync(path, 'utf8'));
  const before = auditReporting(data.taxonomies);
  attachReportingFiles(data.taxonomies, data.reportingModules);
  console.log(JSON.stringify({ before, after: auditReporting(data.taxonomies) }, null, 2));
}
