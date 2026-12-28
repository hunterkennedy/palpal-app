import { cookies } from 'next/headers';
import { redirect } from 'next/navigation';
import nextDynamic from 'next/dynamic';
import { verifyAdminToken } from '@/lib/auth';

const AdminConsole = nextDynamic(() => import('@/components/admin/AdminConsole'), {
  loading: () => (
    <div className="ac-root" style={{ alignItems: 'center', justifyContent: 'center' }}>
      <div className="ac-card" style={{ padding: 30, textAlign: 'center' }}>
        <div className="spinner" role="status" aria-label="Loading admin console" />
      </div>
    </div>
  ),
});

export const dynamic = 'force-dynamic';

export default async function AdminPage() {
  const session = (await cookies()).get('palpal_admin_session');
  if (!session || !(await verifyAdminToken(session.value))) {
    redirect('/admin/login');
  }

  return <AdminConsole />;
}
