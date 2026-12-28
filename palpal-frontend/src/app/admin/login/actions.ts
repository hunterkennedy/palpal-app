'use server';

import { cookies, headers } from 'next/headers';
import { redirect } from 'next/navigation';
import { ADMIN_SESSION_SECONDS, createAdminToken } from '@/lib/auth';
import { checkAdminRateLimit, resetAdminRateLimit } from '@/lib/adminRateLimit';
import { getClientIpFromHeaders } from '@/lib/validation';
import { verifyAdminPassword } from '@/lib/adminPassword';
import { getSecret } from '@/lib/serverSecrets';

export async function loginAction(formData: FormData) {
  const requestHeaders = await headers();
  const rateKey = `admin:login:${getClientIpFromHeaders(requestHeaders)}`;
  const attempt = checkAdminRateLimit(rateKey, 8, 15 * 60_000);
  // Secondary global cap slows distributed guessing against the single admin password.
  const globalAttempt = checkAdminRateLimit('admin:login:global', 100, 15 * 60_000);
  if (!attempt.ok || !globalAttempt.ok) {
    redirect('/admin/login?error=rate');
  }

  const rawPassword = formData.get('password');
  const password = typeof rawPassword === 'string' ? rawPassword : '';
  const valid = verifyAdminPassword(password, {
    hash: getSecret('ADMIN_PASSWORD_HASH'),
    plain: getSecret('ADMIN_PASSWORD'),
  });
  if (!password || !valid) {
    redirect('/admin/login?error=1');
  }
  resetAdminRateLimit(rateKey);

  const token = await createAdminToken();
  (await cookies()).set('palpal_admin_session', token, {
    httpOnly: true,
    // Secure by default; only local plain-HTTP development skips it.
    secure: process.env.NODE_ENV !== 'development',
    sameSite: 'strict',
    maxAge: ADMIN_SESSION_SECONDS,
    path: '/',
  });
  redirect('/admin');
}
