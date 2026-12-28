'use server';

import { cookies, headers } from 'next/headers';
import { redirect } from 'next/navigation';
import { ADMIN_SESSION_SECONDS, createAdminToken } from '@/lib/auth';
import { attemptAdminLogin } from '@/lib/adminLogin';
import { getClientIpFromHeaders } from '@/lib/validation';
import { getAdminCredentialsFromEnv } from '@/lib/adminPassword';

export async function loginAction(formData: FormData) {
  const requestHeaders = await headers();
  const ip = getClientIpFromHeaders(requestHeaders);
  const rawPassword = formData.get('password');
  const password = typeof rawPassword === 'string' ? rawPassword : '';

  const outcome = attemptAdminLogin(ip, password, getAdminCredentialsFromEnv());
  if (outcome === 'rate') {
    redirect('/admin/login?error=rate');
  }
  if (outcome !== 'ok') {
    redirect('/admin/login?error=1');
  }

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
