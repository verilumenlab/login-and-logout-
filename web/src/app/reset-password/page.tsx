'use client';

import { useEffect } from 'react';

/**
 * Target of the password-reset email link (/reset-password?token=...).
 * The reset form lives on the sign-in page, so hand the token over to it.
 */
export default function ResetPasswordPage() {
  useEffect(() => {
    const token = new URLSearchParams(window.location.search).get('token');
    window.location.replace(token ? `/login?reset_token=${encodeURIComponent(token)}` : '/login');
  }, []);

  return <p className="text-center text-sm text-slate-500 py-16">Opening password reset…</p>;
}
