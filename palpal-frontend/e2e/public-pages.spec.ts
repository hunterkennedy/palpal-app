import { expect, test, type Page } from '@playwright/test';

function scriptSrcTokens(csp: string): string[] {
  const scriptSrc = csp
    .split(';')
    .map((part) => part.trim().split(/\s+/))
    .find((tokens) => tokens[0]?.toLowerCase() === 'script-src');
  expect(scriptSrc, 'expected script-src directive').toBeTruthy();
  return scriptSrc!;
}

function extractHeaderNonce(csp: string): string {
  const tokens = scriptSrcTokens(csp);
  expect(tokens).toContain("'strict-dynamic'");
  expect(tokens).not.toContain("'unsafe-inline'");
  expect(tokens).not.toContain("'unsafe-eval'");
  const nonceTokens = tokens.filter((token) => token.startsWith("'nonce-") && token.endsWith("'"));
  expect(nonceTokens, 'expected exactly one nonce in script-src').toHaveLength(1);
  const nonce = nonceTokens[0].slice("'nonce-".length, -1);
  expect(nonce.length).toBeGreaterThan(0);
  return nonce;
}

async function expectEveryScriptHasHeaderNonce(page: Page, csp: string): Promise<string> {
  const headerNonce = extractHeaderNonce(csp);
  const scripts = await page.evaluate(() =>
    Array.from(document.scripts).map((script) => ({
      nonce: script.nonce,
      src: script.getAttribute('src'),
    })),
  );
  expect(scripts.length, 'expected at least one <script> tag').toBeGreaterThan(0);
  for (const script of scripts) {
    expect(
      script.nonce,
      `script missing/mismatched nonce (src=${script.src ?? 'inline'})`,
    ).toBe(headerNonce);
  }
  return headerNonce;
}

test('about page renders and every script carries the matching CSP nonce', async ({ page }) => {
  const response = await page.goto('/about');
  expect(response).not.toBeNull();
  expect(response?.status()).toBe(200);

  const csp = response?.headers()['content-security-policy'];
  expect(csp, 'expected Content-Security-Policy header').toBeTruthy();
  await expectEveryScriptHasHeaderNonce(page, csp!);

  await expect(page.getByRole('heading', { level: 1, name: 'About palpal' })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'Search Tips' })).toBeVisible();
  await expect(page.getByRole('link', { name: 'Privacy Policy' }).first()).toBeVisible();
});

test('404 page for a dotted non-asset path still receives CSP with matching script nonces', async ({ page }) => {
  const response = await page.goto('/foo.bar');
  expect(response).not.toBeNull();
  expect(response?.status()).toBe(404);

  const csp = response?.headers()['content-security-policy'];
  expect(csp, 'expected Content-Security-Policy header on /foo.bar').toBeTruthy();
  await expectEveryScriptHasHeaderNonce(page, csp!);
});

test('CSP nonces are distinct across requests', async ({ request }) => {
  const first = await request.get('/about');
  const second = await request.get('/about');
  expect(first.status()).toBe(200);
  expect(second.status()).toBe(200);
  const firstCsp = first.headers()['content-security-policy'];
  const secondCsp = second.headers()['content-security-policy'];
  expect(firstCsp).toBeTruthy();
  expect(secondCsp).toBeTruthy();
  expect(extractHeaderNonce(firstCsp)).not.toBe(extractHeaderNonce(secondCsp));
});

test('admin cookie gate still redirects to login with a CSP header', async ({ request }) => {
  const response = await request.get('/admin', { maxRedirects: 0 });
  expect(response.status()).toBeGreaterThanOrEqual(300);
  expect(response.status()).toBeLessThan(400);
  expect(response.headers()['location']).toContain('/admin/login');
  const csp = response.headers()['content-security-policy'];
  expect(csp, 'expected Content-Security-Policy header on admin redirect').toBeTruthy();
  extractHeaderNonce(csp);
});
