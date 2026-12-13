// The cookie login of the site (tangentswarm #554, server/site-auth.mts).
//
// nginx answers 401 for /status/api/ when the session cookie is missing or too old. The page
// then opens the login page, with the current address as the goal to come back to.
export const LOGIN_PATH = '/site-login';
export const LOGOUT_PATH = '/site-logout';

export function loginUrl(loc: { pathname: string; search: string } = location): string {
  return `${LOGIN_PATH}?goal=${encodeURIComponent(loc.pathname + loc.search)}`;
}

let leaving = false;

// fetch for the page's own API. A 401 opens the login page one time; the answer still goes
// back to the caller, which shows its usual error until the browser leaves the page.
export async function apiFetch(
  input: string,
  init?: RequestInit,
  go: (url: string) => void = (url) => location.assign(url),
): Promise<Response> {
  const res = await fetch(input, init);
  if (res.status === 401 && !leaving) {
    leaving = true;
    go(loginUrl());
  }
  return res;
}

// For tests.
export function resetLeaving(): void {
  leaving = false;
}
