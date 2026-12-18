import React, { useCallback, useEffect, useState } from 'react';
import { apiCall } from './api';
import Auth from './pages/Auth';
import Dispatch from './pages/Dispatch';
import Room from './pages/Room';

export default function App() {
  const [token, setToken] = useState(() => localStorage.getItem('gatepool_token') || '');
  const [user, setUser] = useState(null);
  const [activePool, setActivePool] = useState(null);
  const [loading, setLoading] = useState(true);
  const [currentView, setCurrentView] = useState('auth');
  const [payPrefSaving, setPayPrefSaving] = useState(false);

  const syncRoute = useCallback((view, poolId) => {
    let targetPath = '/auth';
    if (view === 'dispatch') targetPath = '/dispatch';
    if (view === 'room' && poolId) targetPath = `/room/${poolId}`;
    if (window.location.pathname !== targetPath) {
      window.history.replaceState(null, '', targetPath);
    }
  }, []);

  useEffect(() => {
    async function checkSession() {
      if (!token) {
        setUser(null);
        setActivePool(null);
        setCurrentView('auth');
        syncRoute('auth');
        setLoading(false);
        return;
      }
      try {
        const data = await apiCall('/me/active-pool');
        setUser(data.user || null);
        if (data.active_pool) {
          setActivePool(data.active_pool);
          setCurrentView('room');
          syncRoute('room', data.active_pool.pool_id);
        } else {
          setActivePool(null);
          setCurrentView('dispatch');
          syncRoute('dispatch');
        }
      } catch (err) {
        console.error('Session error:', err);
        localStorage.removeItem('gatepool_token');
        setToken('');
        setUser(null);
        setActivePool(null);
        setCurrentView('auth');
        syncRoute('auth');
      } finally {
        setLoading(false);
      }
    }
    checkSession();
  }, [token, syncRoute]);

  const handleAuthenticated = (nextToken) => {
    localStorage.setItem('gatepool_token', nextToken);
    setToken(nextToken);
  };

  const handleJoinedPool = useCallback(
    (pool) => {
      setActivePool(pool);
      setCurrentView('room');
      syncRoute('room', pool?.pool_id);
    },
    [syncRoute]
  );

  const handleExitedPool = useCallback(() => {
    setActivePool(null);
    setCurrentView('dispatch');
    syncRoute('dispatch');
  }, [syncRoute]);

  const handleTogglePayPref = async () => {
    if (!token || payPrefSaving) return;
    const current = user?.payment_pref || 'UPI';
    const next = current === 'UPI' ? 'CASH' : 'UPI';
    setPayPrefSaving(true);
    try {
      const res = await apiCall('/verify-id', {
        method: 'POST',
        body: JSON.stringify({ action: 'update_profile', payment_pref: next }),
      });
      if (res.user) {
        setUser(res.user);
      } else {
        setUser((prev) => ({ ...(prev || {}), payment_pref: next }));
      }
    } catch (err) {
      console.error('Could not update payment preference:', err);
    } finally {
      setPayPrefSaving(false);
    }
  };

  if (loading) {
    return (
      <div className="app-shell" style={{ display: 'flex', alignItems: 'center', justifyContent: 'center', fontWeight: 800 }}>
        LOADING GATEPOOL...
      </div>
    );
  }

  const isWomenShell = currentView === 'room' && Boolean(activePool?.women_only);

  return (
    <div className={`app-shell ${isWomenShell ? 'women-mode' : ''}`}>
      <header>
        <div className="logo-wrap">
          <span className="logo-badge mono">GP</span>
          <span className="logo-text">GATEPOOL</span>
        </div>
        <div className="header-pills">
          {token && (
            <button
              className="pay-pill mono"
              disabled={payPrefSaving}
              onClick={handleTogglePayPref}
              title="Toggle default payment preference"
            >
              {user?.payment_pref || 'UPI'}
            </button>
          )}
        </div>
      </header>

      {currentView === 'auth' && (
        <Auth onAuthenticated={handleAuthenticated} />
      )}

      {currentView === 'dispatch' && (
        <Dispatch onJoinedPool={handleJoinedPool} />
      )}

      {currentView === 'room' && activePool && (
        <Room
          initialPool={activePool}
          user={user}
          onPoolUpdated={setActivePool}
          onExitedPool={handleExitedPool}
        />
      )}
    </div>
  );
}
