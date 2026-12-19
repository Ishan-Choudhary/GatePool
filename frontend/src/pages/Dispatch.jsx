import React, { useState, useEffect } from 'react';
import { apiCall } from '../api';

const HUBS = [
  { id: 'GUNDAVALI_METRO', name: 'GUNDAVALI METRO', line: 'LINE 7', distanceKm: 1.8 },
  { id: 'DN_NAGAR_METRO', name: 'DN NAGAR METRO', line: 'LINE 1/2A', distanceKm: 3.2 },
  { id: 'ANDHERI_STATION', name: 'ANDHERI STATION', line: 'WEST', distanceKm: 2.4 },
];

function formatCurrentTime() {
  return new Date().toLocaleTimeString('en-IN', { hour: 'numeric', minute: '2-digit' });
}

export default function Dispatch({ onJoinedPool }) {
  const [selectedHub, setSelectedHub] = useState('GUNDAVALI_METRO');
  const [womenOnly, setWomenOnly] = useState(false);
  const [hubCounts, setHubCounts] = useState(null);
  const [statsLoading, setStatsLoading] = useState(true);
  const [statsError, setStatsError] = useState('');
  const [currentTime, setCurrentTime] = useState(() => formatCurrentTime());
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    const timer = setInterval(() => setCurrentTime(formatCurrentTime()), 30000);
    return () => clearInterval(timer);
  }, []);

  useEffect(() => {
    let cancelled = false;

    async function loadHubCounts() {
      setStatsLoading(true);
      setStatsError('');
      try {
        const res = await apiCall(`/hubs/stats?women_only=${womenOnly}`);
        if (!cancelled) {
          setHubCounts(res.hub_counts || {});
        }
      } catch (err) {
        if (!cancelled) {
          setHubCounts(null);
          setStatsError(err.message || 'Could not load live hub counts');
        }
      } finally {
        if (!cancelled) {
          setStatsLoading(false);
        }
      }
    }

    loadHubCounts();
    return () => {
      cancelled = true;
    };
  }, [womenOnly]);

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
    } finally {
      setLoading(false);
    }
  };

  const hubSub = (hub) => {
    if (statsLoading) {
      return `${hub.distanceKm} km · loading active riders…`;
    }
    if (statsError) {
      return `${hub.distanceKm} km · live counts unavailable`;
    }
    const count = hubCounts?.[hub.id] ?? 0;
    return `${hub.distanceKm} km · ${count} active riders waiting`;
  };

  return (
    <main>
      <div>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '14px' }}>
          <div>
            <div className="label" style={{ marginBottom: '2px' }}>Departure Gate</div>
            <div style={{ fontWeight: 800, fontSize: '16px' }}>MPSTME Main Gate · {currentTime}</div>
          </div>
        </div>

        {error && (
          <div style={{ background: '#FEE2E2', border: '1.5px solid #DC2626', color: '#DC2626', padding: '8px 10px', borderRadius: '8px', fontSize: '12px', fontWeight: 700, marginBottom: '12px' }}>
            {error}
          </div>
        )}

        {statsError && (
          <div style={{ background: '#FFFBEB', border: '1.5px solid #F59E0B', color: '#92400E', padding: '8px 10px', borderRadius: '8px', fontSize: '12px', fontWeight: 700, marginBottom: '12px' }}>
            {statsError}
          </div>
        )}

        <div className="label">1. Select Transit Hub (3 Fixed Routes)</div>
        <div style={{ fontSize: '10px', fontWeight: 600, color: '#525252', margin: '-2px 0 10px', lineHeight: 1.35 }}>
          Final fare locks when your Captain uploads the booking screenshot.
        </div>
        <div className="hub-list">
          {HUBS.map((h) => (
            <div
              key={h.id}
              className={`hub-card brutal-card ${selectedHub === h.id ? 'selected' : ''}`}
              onClick={() => setSelectedHub(h.id)}
            >
              <div>
                <div className="hub-title">{h.name} <span className="line-tag">{h.line}</span></div>
                <div className="hub-sub">{hubSub(h)}</div>
              </div>
              {selectedHub === h.id && (
                <span
                  aria-hidden="true"
                  style={{
                    width: '18px',
                    height: '18px',
                    borderRadius: '50%',
                    border: '2px solid #111111',
                    background: '#F7F6F2',
                    display: 'inline-flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    flexShrink: 0,
                  }}
                >
                  <span
                    style={{
                      width: '8px',
                      height: '8px',
                      borderRadius: '50%',
                      background: '#111111',
                    }}
                  />
                </span>
              )}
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
