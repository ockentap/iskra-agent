export const SITE_URL = 'https://ockentap.github.io/iskra-agent';
/** No pre-cutover host: the fork site has only ever had one origin, so the search
 * index has nothing older to redirect. Kept as a separate export because the index
 * accepts either origin. */
export const LEGACY_SITE_URL = SITE_URL;
export const DOCS_BASE_PATH = '/docs';
/** GitHub Pages serves the fork as a project page: absolute URLs carry the
 * project prefix, while framework hrefs stay rooted at DOCS_BASE_PATH. */
export const SITE_ORIGIN = new URL(SITE_URL).origin;
export const SITE_PATH = new URL(SITE_URL).pathname.replace(/\/$/, '');

/** Map an absolute URL's pathname onto the framework's docs-rooted form. */
export function docsPathname(pathname: string): string {
  return hasPrefix(pathname, SITE_PATH) ? pathname.slice(SITE_PATH.length) || '/' : pathname;
}
export const LOCALES = ['en', 'zh-Hans'] as const;

/** The skills and plugins catalogs moved off /docs; the edge 308s the old hubs here. */
export const MARKETPLACE_URL = {
  skills: `${SITE_URL}/marketplace?kind=skills`,
  plugins: `${SITE_URL}/marketplace?kind=plugins`,
} as const;
export type Locale = (typeof LOCALES)[number];

function isOutsidePath(href: string): boolean {
  return /^(?:[a-z][a-z\d+.-]*:|\/\/|#)/i.test(href);
}

function hasPrefix(path: string, prefix: string): boolean {
  return path === prefix || path.startsWith(`${prefix}/`);
}

/** Return the logical page path, independent of its deployment and language. */
export function splitLocalePath(href: string): { locale: Locale; path: string } {
  const suffixIndex = href.search(/[?#]/);
  const suffix = suffixIndex < 0 ? '' : href.slice(suffixIndex);
  let path = suffixIndex < 0 ? href : href.slice(0, suffixIndex);
  if (hasPrefix(path, DOCS_BASE_PATH)) path = path.slice(DOCS_BASE_PATH.length);
  const locale = hasPrefix(path, '/zh-Hans') ? 'zh-Hans' : 'en';
  if (locale === 'zh-Hans') path = path.slice('/zh-Hans'.length);
  return { locale, path: (path || '/') + suffix };
}

/** Next links own basePath; only the language belongs in their href. */
export function localizedHref(href: string, locale: Locale = 'en'): string {
  if (isOutsidePath(href)) return href;
  const { path } = splitLocalePath(href.startsWith('/') ? href : `/${href}`);
  return locale === 'en' ? path : `/zh-Hans${path === '/' ? '' : path}`;
}

/** Native anchors, images and fetch do not receive Next's automatic basePath. */
export function publicHref(href: string): string {
  if (isOutsidePath(href)) return href;
  const path = href.startsWith('/') ? href : `/${href}`;
  return hasPrefix(path.split(/[?#]/, 1)[0], DOCS_BASE_PATH) ? path : `${DOCS_BASE_PATH}${path}`;
}

/** The public URL for a page: slashless, like every link the site renders
 * (trailingSlash is off). The production edge answers `/docs/x/` with a 308
 * to `/docs/x` and serves `/docs/x` from the export's `x/index.html`. */
/** Absolute URL for a framework href, carrying the deployment prefix. */
export function absoluteHref(href: string): string {
  return new URL(`${SITE_PATH}${publicHref(href)}`, SITE_URL).href;
}

export function canonicalUrl(href: string): string {
  const url = new URL(absoluteHref(href));
  url.pathname = url.pathname.replace(/\/+$/, '');
  return url.href;
}
