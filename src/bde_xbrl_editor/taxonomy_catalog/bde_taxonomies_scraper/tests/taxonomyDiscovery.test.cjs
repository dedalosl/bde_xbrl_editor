const assert = require('node:assert/strict');
const { test } = require('node:test');
const { BDECrawler } = require('../src/crawler');

test('discovers the monthly taxonomy without truncating its long title', async () => {
  const baseUrl = 'https://www.bde.es';
  const categoryPath = '/wbe/es/punto-informacion/contenidos/informacion-financiera-a-remitir-entidades-supervisadas/entidades-credito/taxonomias/vigentes/entidades-credito-establecimientos-financieros/';
  const title = 'Información para el Banco de España - Estados financieros reservados mensuales (reservados_m_2026_03)';
  const detailPath = `${categoryPath}informacion-para-el-banco-de-espana---estados-financieros-reservados-mensuales-reservados_m_2026_03.html`;
  const anchor = (href, textContent) => ({ getAttribute: () => href, textContent });
  const visited = [];
  let currentUrl;
  const crawler = new BDECrawler();
  crawler.page = {
    goto: async (url) => { currentUrl = url; },
    waitForTimeout: async () => {},
    evaluate: async (callback, argument) => {
      const previousDocument = global.document;
      global.document = {
        querySelectorAll: () => currentUrl === baseUrl + categoryPath
          ? [anchor(detailPath, title), anchor(detailPath, 'Siguiente')]
          : [anchor(categoryPath, 'Category')],
      };
      try {
        return callback(argument);
      } finally {
        global.document = previousDocument;
      }
    },
  };
  crawler.scrapeTaxonomyDetail = async (url, name, status) => {
    visited.push({ url, name, status });
    return { id: 'monthly', name, sourceUrl: url };
  };

  const taxonomies = await crawler.scrapeSection('vigente', {});

  assert.equal(title.length, 101);
  assert.deepEqual(visited, [{ url: baseUrl + detailPath, name: title, status: 'vigente' }]);
  assert.equal(taxonomies.length, 1);
});

test('discovers publicos_2023_03 on page two and follows further BdE pagination once', async () => {
  const baseUrl = 'https://www.bde.es';
  const categoryPath = '/wbe/es/punto-informacion/contenidos/informacion-financiera-a-remitir-entidades-supervisadas/entidades-credito/taxonomias/vigentes/entidades-credito-establecimientos-financieros/';
  const listing = baseUrl + categoryPath;
  const monthly = categoryPath + 'reservados_m_2026_03.html';
  const publicos = categoryPath + 'informacion-para-banco-espana-estados-financieros-publicos-publicos202303.html';
  const annual = categoryPath + 'reservados_s_a_2022_06.html';
  const publicosName = 'Información para el Banco de España - Estados financieros públicos (publicos_2023_03)';
  const anchor = (href, textContent) => ({ getAttribute: () => href, textContent });
  const fixtures = new Map([
    [listing, [
      anchor(monthly, 'Estados financieros reservados mensuales'),
      anchor('?page=2', 'Siguiente'),
      anchor(listing + '?page=2', 'Página 2'),
      anchor('https://example.com' + categoryPath + '?page=9', 'Siguiente'),
      anchor('../otra-categoria/?page=4', 'Siguiente'),
    ]],
    [listing + '?page=2', [
      anchor(monthly, 'Estados financieros reservados mensuales'),
      anchor(publicos, publicosName),
      anchor('?page=1', 'Volver'),
      anchor(categoryPath + '?page=3', 'Siguiente'),
    ]],
    [listing + '?page=3', [
      anchor(annual, 'Estados financieros reservados semestrales y anuales'),
      anchor('?page=2', 'Volver'),
    ]],
  ]);
  let currentUrl;
  const opened = [];
  const details = [];
  const crawler = new BDECrawler();
  crawler.page = {
    goto: async (url) => { opened.push(url); currentUrl = url; },
    waitForTimeout: async () => {},
    evaluate: async (callback, argument) => {
      const previousDocument = global.document;
      global.document = {
        querySelectorAll: () => fixtures.get(currentUrl) ?? [anchor(categoryPath, 'Category')],
      };
      try {
        return callback(argument);
      } finally {
        global.document = previousDocument;
      }
    },
  };
  crawler.scrapeTaxonomyDetail = async (url, name, status) => {
    details.push({ url, name, status });
    return { id: url, name, status };
  };

  const taxonomies = await crawler.scrapeSection('vigente', {});

  assert.deepEqual(opened.slice(1), [listing, listing + '?page=2', listing + '?page=3']);
  assert.deepEqual(details.map(({ url }) => url), [monthly, publicos, annual].map(path => baseUrl + path));
  assert.deepEqual(taxonomies[1], { id: baseUrl + publicos, name: publicosName, status: 'vigente' });
});

test('keeps already discovered taxonomy links if another listing page is unavailable', async () => {
  const listing = 'https://www.bde.es/wbe/es/punto-informacion/taxonomias/vigentes/entidades-credito/';
  const monthly = listing + 'reservados_m_2026_03.html';
  const pageLinks = [
    { getAttribute: () => monthly, textContent: 'Estados financieros reservados mensuales' },
    { getAttribute: () => '?page=2', textContent: 'Siguiente' },
  ];
  const crawler = new BDECrawler();
  let currentUrl;
  crawler.page = {
    goto: async (url) => {
      currentUrl = url;
      return { ok: () => url === listing, status: () => 503 };
    },
    waitForTimeout: async () => {},
    evaluate: async (callback, argument) => {
      assert.equal(currentUrl, listing);
      const previousDocument = global.document;
      global.document = { querySelectorAll: () => pageLinks };
      try {
        return callback(argument);
      } finally {
        global.document = previousDocument;
      }
    },
  };

  assert.deepEqual(await crawler.collectCategoryTaxonomyLinks(listing), [
    { href: monthly, text: 'Estados financieros reservados mensuales' },
  ]);
  assert.equal(currentUrl, listing + '?page=2');
});
