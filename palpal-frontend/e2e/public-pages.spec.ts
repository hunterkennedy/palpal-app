import { expect, test } from '@playwright/test';

test('about page renders and scripts carry the matching CSP nonce', async ({ page }) => {
  const response = await page.goto('/about');
  expect(response).not.toBeNull();
  expect(response?.status()).toBe(200);

  const csp = response?.headers()['content-security-policy'];
  expect(csp, 'expected Content-Security-Policy header').toBeTruthy();

  const scriptSrc = csp!
    .split(';')
    .map((part) => part.trim().split(/\s+/))
    .find((tokens) => tokens[0]?.toLowerCase() === 'script-src');
  expect(scriptSrc, 'expected script-src directive').toBeTruthy();
  expect(scriptSrc).toContain("'strict-dynamic'");
  expect(scriptSrc).not.toContain("'unsafe-inline'");

  const nonceToken = scriptSrc!.find((token) => token.startsWith("'nonce-"));
  expect(nonceToken).toBeTruthy();
  const headerNonce = nonceToken!.slice("'nonce-".length, -1);
  expect(headerNonce.length).toBeGreaterThan(0);

  const scriptNonces = await page.evaluate(() =>
    Array.from(document.scripts)
      .map((script) => script.nonce)
      .filter(Boolean),
  );
  expect(scriptNonces.length).toBeGreaterThan(0);
  for (const nonce of scriptNonces) {
    expect(nonce).toBe(headerNonce);
  }

  await expect(page.getByRole('heading', { level: 1, name: 'About palpal' })).toBeVisible();
  await expect(page.getByRole('heading', { name: 'The Story' })).toBeVisible();
  await expect(page.getByRole('link', { name: 'Privacy Policy' }).first()).toBeVisible();
});
