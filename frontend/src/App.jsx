import React, { useState, useEffect } from 'react';
import { apiCall } from './api';

export default function App() {
  const [token, setToken] = useState(() => localStorage.getItem('gatepool_token') || '');
  const [activePool, setActivePool] = useState(null);
  const [loading, setLoading] = useState(true);
  const [currentView, setCurrentView] = useState('auth'); // 'auth' | 'dispatch' | 'room'

  useEffect(() => {
    async function checkSession() {
      if (!token) {
        setLoading(false);
        setCurrentView('auth');
        return;
      }
      try {
        const data = await apiCall('/me/active-pool');
        if (data.active_pool) {
          setActivePool(data.active_pool);
          setCurrentView('room');
        } else {
          setCurrentView('dispatch');
        }
      } catch (err) {
        console.error('Session error:', err);
        localStorage.removeItem('gatepool_token');
        setToken('');
        setCurrentView('auth');
      } finally {
        setLoading(false);
      }
    }
    checkSession();
  }, [token]);

  if (loading) {
    return (
      <div className="app-shell" style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', fontWeight: 800 }}>
        LOADING GATEPOOL...
      </div>
    );
  }

  return (
    <div className="app-shell">
      <header>
        <div className="logo-wrap">
          <span className="logo-badge mono">GP</span>
          <span className="logo-text">GATEPOOL</span>
        </div>
        <div className="header-pills">
          <span className="verified-pill">● @nmims.edu.in</span>
          <button className="pay-pill mono" onClick={() => alert('Payment preference toggles in dispatch')}>UPI</button>
        </div>
      </header>

      {currentView === 'auth' && (
        <AuthScreen onAuthenticated={(tok) => {
          localStorage.setItem('gatepool_token', tok);
          setToken(tok);
          setCurrentView('dispatch');
        }} />
      )}

      {currentView === 'dispatch' && (
        <DispatchScreen token={token} onJoinedPool={(pool) => {
          setActivePool(pool);
          setCurrentView('room');
        }} />
      )}

      {currentView === 'room' && (
        <main style={{ padding: '20px', textAlign: 'center' }}>
          <h2 style={{ fontSize: '18px', fontWeight: 800, marginBottom: '10px' }}>Active Pool Room: {activePool?.pool_id}</h2>
          <p style={{ fontSize: '13px', color: '#525252', marginBottom: '20px' }}>Status: {activePool?.status} ({activePool?.riders?.length}/3 riders)</p>
          <button className="brutal-btn primary-cta" onClick={() => setCurrentView('dispatch')}>
            ← Back to Dispatch
          </button>
        </main>
      )}
    </div>
  );
}

function AuthScreen({ onAuthenticated }) {
  const [tab, setTab] = useState('email'); // 'email' | 'ocr'
  const [email, setEmail] = useState('');
  const [otpSent, setOtpSent] = useState(false);
  const [otp, setOtp] = useState('');
  const [gender, setGender] = useState('M');
  const [paymentPref, setPaymentPref] = useState('UPI');
  const [upiId, setUpiId] = useState('');
  const [error, setError] = useState('');
  const [loading, setLoading] = useState(false);

  // OCR state
  const [file, setFile] = useState(null);

  const handleEmailAuth = (e) => {
    e.preventDefault();
    if (!email.endsWith('.edu.in') && !email.endsWith('.ac.in') && !email.includes('nmims') && !email.includes('svkm')) {
      setError('Please use a valid institutional email (.edu.in, .ac.in, @nmims.edu.in, @svkm.ac.in)');
      setTab('ocr');
      return;
    }
    setError('');
    setLoading(true);
    setTimeout(() => {
      setLoading(false);
      setOtpSent(true);
    }, 600);
  };

  const handleVerifyOtp = (e) => {
    e.preventDefault();
    if (otp.length < 6) {
      setError('Enter 6-digit OTP');
      return;
    }
    // Mock login success token for demo/integration
    const mockToken = btoa(JSON.stringify({ email, gender, verified: true }));
    onAuthenticated(mockToken);
  };

  const handleOcrUpload = async (e) => {
    e.preventDefault();
    if (!file) {
      setError('Please select a college ID card photo');
      return;
    }
    setError('');
    setLoading(true);
    try {
      // Simulate ID OCR validation
      setTimeout(() => {
        setLoading(false);
        const mockToken = btoa(JSON.stringify({ email: 'student.ocr@college.edu.in', verified: true }));
        onAuthenticated(mockToken);
      }, 1000);
    } catch (err) {
      setError(err.message || 'OCR Verification failed');
      setLoading(false);
    }
  };

  return (
    <main>
      <div>
        <div style={{ display: 'flex', gap: '8px', marginBottom: '16px' }}>
          <button 
            className={`brutal-btn part-btn ${tab === 'email' ? 'active-any' : ''}`}
            onClick={() => setTab('email')}
            style={{ flex: 1 }}
          >
            Institutional Email
          </button>
          <button 
            className={`brutal-btn part-btn ${tab === 'ocr' ? 'active-any' : ''}`}
            onClick={() => setTab('ocr')}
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

        {tab === 'email' && !otpSent && (
          <form onSubmit={handleEmailAuth}>
            <div className="label">Institutional Email</div>
            <input 
              type="email" 
              className="brutal-input" 
              placeholder="e.g. student@nmims.edu.in"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              required
            />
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
            <button type="submit" className="brutal-btn primary-cta" disabled={loading}>
              {loading ? 'SENDING OTP...' : 'SEND 6-DIGIT OTP →'}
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
            <button type="submit" className="brutal-btn primary-cta">
              VERIFY & ENTER GATEPOOL →
            </button>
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

function DispatchScreen({ token, onJoinedPool }) {
  const [selectedHub, setSelectedHub] = useState('GUNDAVALI_METRO');
  const [womenOnly, setWomenOnly] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  const hubs = [
    { id: 'GUNDAVALI_METRO', name: 'GUNDAVALI METRO', line: 'LINE 7', sub: '1.8 km · 4 active riders waiting', price: '₹32', solo: 'vs ₹96 solo' },
    { id: 'DN_NAGAR_METRO', name: 'DN NAGAR METRO', line: 'LINE 1/2A', sub: '3.2 km · 2 active riders waiting', price: '₹40', solo: 'vs ₹120 solo' },
    { id: 'ANDHERI_STATION', name: 'ANDHERI STATION', line: 'WEST', sub: '2.4 km · 5 active riders waiting', price: '₹35', solo: 'vs ₹105 solo' },
  ];

  const handleMatch = async (priority = 0) => {
    setError('');
    setLoading(true);
    try {
      const res = await apiCall('/match', {
        method: 'POST',
        body: JSON.stringify({
          gate: 'MPSTME Main Gate',
          hub: selectedHub,
          women_only: womenOnly,
          priority: priority
        })
      });
      if (res.pool) {
        onJoinedPool(res.pool);
      }
    } catch (err) {
      setError(err.message || 'Failed to find pool');
      setLoading(false);
    }
  };

  return (
    <main>
      <div>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '14px' }}>
          <div>
            <div className="label" style={{ marginBottom: '2px' }}>Departure Gate</div>
            <div style={{ fontWeight: 800, fontSize: '16px' }}>MPSTME Main Gate · 6:04 PM</div>
          </div>
          <span className="mono" style={{ fontSize: '11px', fontWeight: 800, background: '#FEF3C7', border: '1.5px solid #111', padding: '4px 8px', borderRadius: '6px' }}>
            SURGE 2.1x
          </span>
        </div>

        {error && (
          <div style={{ background: '#FEE2E2', border: '1.5px solid #DC2626', color: '#DC2626', padding: '8px 10px', borderRadius: '8px', fontSize: '12px', fontWeight: 700, marginBottom: '12px' }}>
            {error}
          </div>
        )}

        <div className="label">1. Select Transit Hub (3 Fixed Routes)</div>
        <div className="hub-list">
          {hubs.map((h) => (
            <div 
              key={h.id} 
              className={`hub-card brutal-card ${selectedHub === h.id ? 'selected' : ''}`}
              onClick={() => setSelectedHub(h.id)}
            >
              <div>
                <div className="hub-title">{h.name} <span className="line-tag">{h.line}</span></div>
                <div className="hub-sub">{h.sub}</div>
              </div>
              <div>
                <div className="hub-price mono">{h.price}</div>
                <div className="hub-solo">{h.solo}</div>
              </div>
            </div>
          ))}
        </div>

        <div className="label">2. Pool Partition</div>
        <div className="grid-2">
          <button 
            className={`brutal-btn part-btn ${!womenOnly ? 'active-any' : ''}`}
            onClick={() => setWomenOnly(false)}
          >
            ANY VERIFIED RIDER
          </button>
          <button 
            className={`brutal-btn part-btn ${womenOnly ? 'active-women' : 'women-text'}`}
            onClick={() => setWomenOnly(true)}
          >
            ♀ WOMEN-ONLY POOL
          </button>
        </div>
      </div>

      <div className="footer-cta">
        <button 
          className="brutal-btn primary-cta" 
          onClick={() => handleMatch(0)}
          disabled={loading}
        >
          {loading ? 'MATCHING...' : 'FIND 3-RIDER POOL →'}
        </button>
        <button 
          className="secondary-link" 
          onClick={() => handleMatch(1)}
          disabled={loading}
        >
          I Already Have an Auto/Cab at Gate (Start Priority Pool)
        </button>
      </div>
    </main>
  );
}
