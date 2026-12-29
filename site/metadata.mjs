import assert from 'node:assert/strict';
import {homePaths, repository} from './home.mjs';

export const origin = 'https://quiteadmin.pro/';
export const escapeHtml = text => text.replaceAll('&', '&amp;').replaceAll('"', '&quot;').replaceAll('<', '&lt;');

const site = {'@type': 'WebSite', '@id': origin + '#website', name: 'quite-admin', url: origin};
const locales = {en: 'en_US', ru: 'ru_RU'};
const imageAlt = {
  en: 'quite-admin for FastAPI and Litestar — product list',
  ru: 'Админка quite-admin для FastAPI и Litestar — таблица товаров',
};

function structuredData(lang, kind, {title, description}, url, image) {
  if (kind === 'home') {
    return {...site, alternateName: 'quiteadmin.pro', about: {
      '@type': 'SoftwareSourceCode', '@id': origin + '#software', name: 'quite-admin', url: origin,
      description, codeRepository: repository, programmingLanguage: 'Python',
      license: repository + '/blob/master/LICENSE', runtimePlatform: 'CPython 3.11–3.15',
    }};
  }

  const index = kind === 'guide-index';
  const trail = [
    {name: 'quite-admin', item: origin + homePaths[lang]},
    {name: lang === 'ru' ? 'Документация' : 'Documentation', item: origin + lang + '/index.html'},
  ];
  if (!index) trail.push({name: title, item: url});
  const breadcrumb = {
    '@type': 'BreadcrumbList',
    itemListElement: trail.map((step, i) => ({'@type': 'ListItem', position: i + 1, ...step})),
  };
  const common = {name: title, description, url, image, isPartOf: site};
  if (index) return {'@type': 'CollectionPage', ...common, breadcrumb};
  return {
    '@type': 'TechArticle', ...common, headline: title,
    mainEntityOfPage: {'@type': 'WebPage', '@id': url, breadcrumb},
  };
}

export function metadata(lang, paths, copy, kind) {
  const url = origin + paths[lang];
  assert.ok(copy.title && copy.description, `Missing metadata for ${url}`);
  const guide = kind === 'guide' || kind === 'guide-index';
  const demo = kind === 'demo';
  const title = escapeHtml(guide ? copy.title + ' | quite-admin' : copy.title);
  const description = escapeHtml(copy.description);
  const image = origin + 'assets/social-' + lang + '.png';
  // Diplodoc pages have a <base> pointing to the root. Demo pages and the RU landing do not.
  const assets = demo || (kind === 'home' && lang === 'ru') ? '../' : '';
  const alternatives = {...paths, 'x-default': paths.en};
  let jsonLd = '';
  if (!demo) {
    const schema = {'@context': 'https://schema.org', inLanguage: lang, ...structuredData(lang, kind, copy, url, image)};
    jsonLd = '\n  <script type="application/ld+json">' + JSON.stringify(schema).replaceAll('<', '\\u003c') + '</script>';
  }
  return `<title>${title}</title>
  <meta name="description" content="${description}">
  <meta name="robots" content="${demo ? 'noindex' : 'max-image-preview:large'}">
  <meta name="application-name" content="quite-admin">
  <link rel="icon" type="image/png" sizes="96x96" href="${assets}favicon-96x96.png">
  <link rel="icon" type="image/svg+xml" sizes="any" href="${assets}logo.svg">
  <link rel="apple-touch-icon" sizes="180x180" href="${assets}apple-touch-icon.png">
  <link rel="canonical" href="${url}">
  ${Object.entries(alternatives).map(([code, path]) =>
    `<link rel="alternate" hreflang="${code}" href="${origin}${path}">`).join('\n  ')}
  <meta property="og:type" content="${kind === 'guide' ? 'article' : 'website'}">
  <meta property="og:site_name" content="quite-admin">
  <meta property="og:locale" content="${locales[lang]}">
  <meta property="og:locale:alternate" content="${locales[lang === 'ru' ? 'en' : 'ru']}">
  <meta property="og:title" content="${title}">
  <meta property="og:description" content="${description}">
  <meta property="og:url" content="${url}">
  <meta property="og:image" content="${image}">
  <meta property="og:image:type" content="image/png">
  <meta property="og:image:width" content="1200">
  <meta property="og:image:height" content="630">
  <meta property="og:image:alt" content="${imageAlt[lang]}">
  <meta name="twitter:card" content="summary_large_image">
  <meta name="twitter:title" content="${title}">
  <meta name="twitter:description" content="${description}">
  <meta name="twitter:image" content="${image}">
  <meta name="twitter:image:alt" content="${imageAlt[lang]}">${jsonLd}`;
}
