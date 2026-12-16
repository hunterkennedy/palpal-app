import { NextResponse } from 'next/server';
import { checkHealth } from '@/lib/conductor';

const NO_STORE = { 'Cache-Control': 'no-store' };

export async function GET() {
  try {
    const health = await checkHealth();
    const isHealthy = health.status === 'ok';
    return NextResponse.json(
      { status: isHealthy ? 'healthy' : 'unhealthy' },
      { status: isHealthy ? 200 : 503, headers: NO_STORE },
    );
  } catch {
    return NextResponse.json(
      { status: 'unhealthy' },
      { status: 503, headers: NO_STORE },
    );
  }
}
