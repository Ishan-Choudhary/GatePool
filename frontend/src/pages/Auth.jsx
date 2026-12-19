import React, { useState } from 'react';
import { apiCall } from '../api';
import { signUpUser, confirmSignUp, resendCode, loginUser } from '../cognito';

const INSTITUTIONAL_SUFFIXES = ['.edu.in', '.ac.in'];
const INSTITUTIONAL_DOMAINS = ['nmims.edu.in', 'svkm.ac.in', 'nmims.in'];

function isInstitutionalEmail(email) {
  const normalized = (email || '').trim().toLowerCase();
  if (normalized.split('@').length !== 2) return false;
  const [localPart, domain] = normalized.split('@');
  if (!localPart || !domain) return false;
  if (INSTITUTIONAL_DOMAINS.includes(domain)) return true;
  return INSTITUTIONAL_SUFFIXES.some(
    (suffix) => domain.endsWith(suffix) && domain.length > suffix.length
  );
}

export default function Auth({ onAuthenticated }) {
  const [tab, setTab] = useState('email');
  const [mode, setMode] = useState('signup');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [otpSent, setOtpSent] = useState(false);
  const [otp, setOtp] = useState('');
  const [gender, setGender] = useState('M');
  const [paymentPref, setPaymentPref] = useState('UPI');
  const [upiId, setUpiId] = useState('');
  const [error, setError] = useState('');
  const [notice, setNotice] = useState('');
  const [loading, setLoading] = useState(false);
  const [file, setFile] = useState(null);

  const saveOnboarding = async () => {
    await apiCall('/verify-id', {
      method: 'POST',
      body: JSON.stringify({
        action: 'update_profile',
        gender,
        payment_pref: paymentPref,
        upi_id: upiId.trim()
      })
    });
  };

  const completeLogin = async (requestedEmail, saveProfile = false) => {
    const normalizedEmail = (requestedEmail || '').trim().toLowerCase();
    const token = await loginUser(normalizedEmail, password);
    if (saveProfile) {
      try {
        await saveOnboarding();
      } catch (err) {
        localStorage.removeItem('gatepool_token');
        throw err;
      }
    }

    let profileUser = null;
    try {
      const profile = await apiCall('/me/active-pool');
      profileUser = profile.user || null;
    } catch (err) {
      localStorage.removeItem('gatepool_token');
      throw err;
    }

    const verified = profileUser?.verified === true || profileUser?.is_verified === true;
    if (isInstitutionalEmail(normalizedEmail) || verified) {
      onAuthenticated(token);
      return;
    }

    setEmail(normalizedEmail);
    setOtpSent(false);
    setOtp('');
    setTab('ocr');
    setNotice(
      `Signed in as ${normalizedEmail}. Upload your MPSTME / NMIMS student ID to unlock pooling.`
    );
  };

  const handleEmailAuth = async (e) => {
    e.preventDefault();
    setError('');
    setNotice('');

    const normalizedEmail = email.trim().toLowerCase();
    setLoading(true);
    try {
      if (mode === 'signup') {
        await signUpUser(normalizedEmail, password);
        setEmail(normalizedEmail);
        setOtpSent(true);
        setNotice('Account created. Enter the 6-digit OTP sent to your email.');
      } else {
        setEmail(normalizedEmail);
        await completeLogin(normalizedEmail, false);
      }
    } catch (err) {
      setError(err.message || (mode === 'signup' ? 'Sign up failed' : 'Login failed'));
    } finally {
      setLoading(false);
    }
  };

  const handleVerifyOtp = async (e) => {
    e.preventDefault();
    setError('');
    setNotice('');

    if (otp.trim().length !== 6) {
      setError('Enter the 6-digit OTP');
      return;
    }

    setLoading(true);
    try {
      await confirmSignUp(email.trim(), otp.trim());
      await completeLogin(email.trim(), true);
    } catch (err) {
      setError(err.message || 'OTP verification failed');
    } finally {
      setLoading(false);
    }
  };

  const handleResendOtp = async () => {
    setError('');
    setNotice('');
    setLoading(true);
    try {
      await resendCode(email.trim());
      setNotice('A fresh 6-digit OTP was sent to your email.');
    } catch (err) {
      setError(err.message || 'Could not resend OTP');
    } finally {
      setLoading(false);
    }
  };

  const handleOcrUpload = async (e) => {
    e.preventDefault();
    setError('');
    setNotice('');

    if (!file) {
      setError('Please select a college ID card photo');
      return;
    }
    if (!['image/jpeg', 'image/jpg', 'image/png'].includes(file.type)) {
      setError('Only JPG and PNG images are supported');
      return;
    }
    if (file.size > 5 * 1024 * 1024) {
      setError('Image exceeds 5 MB limit. Please compress and retry.');
      return;
    }

    const token = localStorage.getItem('gatepool_token');
    if (!token) {
      setError('Please sign in first to verify your College ID.');
      return;
    }

    setLoading(true);
    try {
      const authHeaders = { Authorization: `Bearer ${token}` };
      const upload = await apiCall('/auth/id-upload-url', {
        method: 'POST',
        headers: authHeaders,
        body: JSON.stringify({
          purpose: 'id_card',
          content_type: file.type,
          file_size: file.size
        })
      });

      const putRes = await fetch(upload.upload_url, {
        method: 'PUT',
        headers: { 'Content-Type': upload.content_type || file.type },
        body: file
      });
      if (!putRes.ok) {
        throw new Error(`S3 upload failed (${putRes.status})`);
      }

      const verifyRes = await apiCall('/verify-id', {
        method: 'POST',
        headers: authHeaders,
        body: JSON.stringify({
          s3_key: upload.s3_key,
          gender,
          payment_pref: paymentPref,
          upi_id: upiId.trim()
        })
      });
      if (verifyRes?.verified !== true) {
        throw new Error(verifyRes?.error || 'OCR verification failed');
      }

      onAuthenticated(token);
    } catch (err) {
      setError(err.message || 'OCR verification failed');
    } finally {
      setLoading(false);
    }
  };

  return (
    <main>
      <div>
        <div style={{ display: 'flex', gap: '8px', marginBottom: '16px' }}>
          <button
            className={`brutal-btn part-btn ${tab === 'email' ? 'active-any' : ''}`}
            onClick={() => { setTab('email'); setError(''); setNotice(''); }}
            style={{ flex: 1 }}
          >
            Institutional Email
          </button>
          <button
            className={`brutal-btn part-btn ${tab === 'ocr' ? 'active-any' : ''}`}
            onClick={() => { setTab('ocr'); setError(''); setNotice(''); }}
            style={{ flex: 1 }}
          >
            ID Card OCR Fallback
          </button>
        </div>

        {error && (
          <div style={{ background: '#FEE2E2', border: '1.5px solid #DC2626', color: '#DC2626', padding: '8px 10px', borderRadius: '8px', fontSize: '12px', fontWeight: 700, marginBottom: '12px' }}>
            {error}
          </div>
        )}

        {notice && (
          <div style={{ background: '#DCFCE7', border: '1.5px solid #15803D', color: '#15803D', padding: '8px 10px', borderRadius: '8px', fontSize: '12px', fontWeight: 700, marginBottom: '12px' }}>
            {notice}
          </div>
        )}

        {tab === 'email' && !otpSent && (
          <form onSubmit={handleEmailAuth}>
            <div style={{ display: 'flex', gap: '8px', marginBottom: '16px' }}>
              <button
                type="button"
                className={`brutal-btn part-btn ${mode === 'signup' ? 'active-any' : ''}`}
                onClick={() => { setMode('signup'); setError(''); setNotice(''); }}
                style={{ flex: 1 }}
              >
                Sign Up
              </button>
              <button
                type="button"
                className={`brutal-btn part-btn ${mode === 'login' ? 'active-any' : ''}`}
                onClick={() => { setMode('login'); setError(''); setNotice(''); }}
                style={{ flex: 1 }}
              >
                Log In
              </button>
            </div>

            <div className="label">Institutional Email</div>
            <input
              type="email"
              className="brutal-input"
              placeholder="e.g. student@nmims.edu.in"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              required
            />
            <div className="label">Password</div>
            <input
              type="password"
              className="brutal-input"
              placeholder="Min 8 chars, lowercase + number"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              minLength={8}
              required
            />
            {mode === 'signup' && (
              <>
                <div className="label">Gender (for Women-Only Partition)</div>
                <select className="brutal-input" value={gender} onChange={(e) => setGender(e.target.value)}>
                  <option value="M">Male</option>
                  <option value="F">Female</option>
                </select>
                <div className="label">Default Payment Preference</div>
                <select className="brutal-input" value={paymentPref} onChange={(e) => setPaymentPref(e.target.value)}>
                  <option value="UPI">UPI</option>
                  <option value="CASH">Cash</option>
                </select>
                <div className="label">UPI ID (Optional)</div>
                <input
                  type="text"
                  className="brutal-input"
                  placeholder="username@upi"
                  value={upiId}
                  onChange={(e) => setUpiId(e.target.value)}
                />
              </>
            )}
            <button type="submit" className="brutal-btn primary-cta" disabled={loading}>
              {loading
                ? (mode === 'signup' ? 'SIGNING UP...' : 'LOGGING IN...')
                : (mode === 'signup' ? 'SIGN UP — SEND OTP →' : 'LOG IN →')}
            </button>
          </form>
        )}

        {tab === 'email' && otpSent && (
          <form onSubmit={handleVerifyOtp}>
            <div className="label">Enter 6-Digit OTP sent to {email}</div>
            <input
              type="text"
              className="brutal-input mono"
              placeholder="123456"
              maxLength="6"
              value={otp}
              onChange={(e) => setOtp(e.target.value)}
              required
            />
            <button type="submit" className="brutal-btn primary-cta" disabled={loading}>
              {loading ? 'VERIFYING OTP...' : 'VERIFY & ENTER GATEPOOL →'}
            </button>
            <div style={{ textAlign: 'center', marginTop: '12px' }}>
              <button
                type="button"
                className="secondary-link"
                onClick={handleResendOtp}
                disabled={loading}
              >
                Resend OTP
              </button>
            </div>
          </form>
        )}

        {tab === 'ocr' && (
          <form onSubmit={handleOcrUpload}>
            <div className="label">Upload Physical College ID Photo</div>
            <input
              type="file"
              accept="image/jpeg,image/png"
              className="brutal-input"
              onChange={(e) => setFile(e.target.files[0])}
              required
            />
            <p style={{ fontSize: '11px', color: '#525252', marginBottom: '14px', lineHeight: '1.4' }}>
              Amazon Textract will verify student status and college keywords from your ID card instantly.
            </p>
            <button type="submit" className="brutal-btn primary-cta" disabled={loading}>
              {loading ? 'VERIFYING ID VIA TEXTRACT...' : 'VERIFY & CONTINUE →'}
            </button>
          </form>
        )}
      </div>

      <div style={{ textAlign: 'center', fontSize: '11px', color: '#525252', fontWeight: 700 }}>
        Secured by AWS Cognito & Textract · Ap-South-1
      </div>
    </main>
  );
}
