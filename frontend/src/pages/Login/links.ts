export function tenantAuthPath(path: '/login' | '/password-reset', tenantSlug?: string | null) {
  return tenantSlug ? `${path}?tenant=${encodeURIComponent(tenantSlug)}` : path;
}
