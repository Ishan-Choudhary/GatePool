import React, { useEffect, useMemo, useRef, useState } from 'react';
import { apiCall } from '../api';

const HUB_LABELS = {
  GUNDAVALI_METRO: 'GUNDAVALI METRO',
  DN_NAGAR_METRO: 'DN NAGAR METRO',
  ANDHERI_STATION: 'ANDHERI STATION',
};

const TACTICAL_CHIPS = [
  { key: 'AT_MAIN_GATE', label: '📍 At Main Gate' },
  { key: 'PINGING_APPS', label: '🟡 Pinging Rapido & Ola' },
  { key: 'HEADING_OUT', label: '🚶 Heading to Gate Now' },
];

function decodeJwtSub(token) {
  try {
    const part = token?.split('.')[1];
    if (!part) return '';
    const b64 = part.replace(/-/g, '+').replace(/_/g, '/');
    return JSON.parse(atob(b64)).sub || '';
  } catch {
    return '';
  }
}

function getLandmark(gate) {
  if ((gate || '').toLowerCase().includes('mpstme')) {
    return 'Main Gate · Nescafe Kiosk';
  }
  return `${gate || 'Main Gate'} · Watchman Cabin`;
}

function formatCountdown(ms) {
  const totalSec = Math.ceil(Math.max(0, ms) / 1000);
  const mins = Math.floor(totalSec / 60);
  const secs = totalSec % 60;
  return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
}

function formatRiderName(rider, currentUserId) {
  if (!rider) return 'WAITING';
  if (rider.user_id === currentUserId) return 'YOU';
  const email = rider.email || '';
  if (email.includes('@')) {
    const local = email.split('@')[0].split('.')[0];
    return local.slice(0, 10).toUpperCase() || 'RIDER';
  }
  return `RIDER-${String(rider.user_id || '').slice(0, 4).toUpperCase()}`;
}

export default function Room({ initialPool, user, onPoolUpdated, onExitedPool }) {
  const [pool, setPool] = useState(initialPool);
  const [nowMs, setNowMs] = useState(() => Date.now());
  const serverOffsetRef = useRef(0);

  const [chatText, setChatText] = useState('');
  const [isSubmitting, setIsSubmitting] = useState(false);
  const [chatSending, setChatSending] = useState(false);
  const [error, setError] = useState('');
  const [showClaimModal, setShowClaimModal] = useState(false);
  const [claimStep, setClaimStep] = useState('');
  const [meetupCodeInput, setMeetupCodeInput] = useState('');
  const [showUpiFallback, setShowUpiFallback] = useState(false);
  const [copiedUpi, setCopiedUpi] = useState(false);
  const [strikeFeedback, setStrikeFeedback] = useState('');
  const [confirmDispute, setConfirmDispute] = useState(false);
  const [fitPhotoUploading, setFitPhotoUploading] = useState(false);
  const [fitPhotoFeedback, setFitPhotoFeedback] = useState('');
  const [expandedFitPhoto, setExpandedFitPhoto] = useState(null);

  const chatListRef = useRef(null);

  const currentUserId = useMemo(
    () => user?.user_id || decodeJwtSub(localStorage.getItem('gatepool_token')),
    [user]
  );

  // Keep local state synced when parent passes a newer pool object
  useEffect(() => {
    if (initialPool && initialPool.pool_id !== pool?.pool_id) {
      setPool(initialPool);
    }
  }, [initialPool, pool?.pool_id]);

  // Poll GET /pool/{id} every 5s, paused while the tab is hidden
  useEffect(() => {
    const poolId = pool?.pool_id;
    if (!poolId) return undefined;

    let cancelled = false;

    async function fetchPool() {
      if (cancelled || document.hidden) return;
      try {
        const res = await apiCall(`/pool/${poolId}`);
        if (cancelled) return;
        if (typeof res.server_now_ms === 'number') {
          serverOffsetRef.current = res.server_now_ms - Date.now();
        }
        if (res.pool) {
          if (
            res.pool.status === 'CLOSED' ||
            (currentUserId && !(res.pool.rider_ids || []).includes(currentUserId))
          ) {
            onExitedPool();
            return;
          }
          setPool(res.pool);
          onPoolUpdated?.(res.pool);
        }
      } catch (err) {
        if (cancelled) return;
        if (
          err.message?.includes('404') ||
          err.message?.includes('410') ||
          err.message?.toLowerCase().includes('not found') ||
          err.message?.toLowerCase().includes('expired')
        ) {
          onExitedPool();
        }
      }
    }

    fetchPool();
    const pollTimer = setInterval(fetchPool, 5000);
    const handleVisibilityChange = () => {
      if (!document.hidden) {
        fetchPool();
      }
    };
    document.addEventListener('visibilitychange', handleVisibilityChange);
    return () => {
      cancelled = true;
      clearInterval(pollTimer);
      document.removeEventListener('visibilitychange', handleVisibilityChange);
    };
  }, [pool?.pool_id, currentUserId, onExitedPool, onPoolUpdated]);

  // Tick 500ms clock for server-synced countdown display
  useEffect(() => {
    const tick = setInterval(() => setNowMs(Date.now()), 500);
    return () => clearInterval(tick);
  }, []);

  useEffect(() => {
    if (!expandedFitPhoto) return undefined;
    const handleKeyDown = (e) => {
      if (e.key === 'Escape') setExpandedFitPhoto(null);
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [expandedFitPhoto]);

  // Auto-scroll ephemeral chat when new messages arrive
  useEffect(() => {
    if (chatListRef.current) {
      chatListRef.current.scrollTop = chatListRef.current.scrollHeight;
    }
  }, [pool?.messages?.length]);

  if (!pool) return null;

  const status = pool.status || 'SEARCHING';
  const riders = pool.riders || [];
  const targetSize = Number(pool.target_size || 3);
  const hubLabel = HUB_LABELS[pool.hub] || pool.hub;
  const landmark = getLandmark(pool.gate);

  const serverNow = nowMs + serverOffsetRef.current;
  const remainingMs =
    status === 'PARTIAL_OPEN' && pool.expires_at
      ? Math.max(0, Number(pool.expires_at) - serverNow)
      : null;
  const isPartialExpired = status === 'PARTIAL_OPEN' && remainingMs === 0;
  const captainDeadline =
    status === 'CAPTAIN_CLAIMED' ? (pool.expires_at ?? pool.captain_timeout_at) : null;
  const captainTimeoutMs =
    status === 'CAPTAIN_CLAIMED' && captainDeadline != null
      ? Math.max(0, Number(captainDeadline) - serverNow)
      : null;
  const isCaptainTimedOut = status === 'CAPTAIN_CLAIMED' && captainTimeoutMs === 0;

  const isCaptain = Boolean(currentUserId && pool.captain_id === currentUserId);
  const captainRider = riders.find((r) => r.user_id === pool.captain_id) || null;
  const meRider = riders.find((r) => r.user_id === currentUserId) || null;
  const coRiders = riders.filter((r) => r.user_id !== pool.captain_id);
  const riderIds = Array.isArray(pool.rider_ids) && pool.rider_ids.length
    ? pool.rider_ids
    : riders.map((r) => r.user_id);
  const verifiedRiders = Array.isArray(pool.verified_riders) ? pool.verified_riders : [];
  const verifiedRiderSet = new Set(verifiedRiders);
  const totalRiders = riderIds.length;
  const verifiedCount = riderIds.filter((id) => verifiedRiderSet.has(id)).length;
  const hasVerifiedMeetup = Boolean(currentUserId && verifiedRiderSet.has(currentUserId));
  const isVerifiedOrCaptain = Boolean(
    currentUserId && (verifiedRiderSet.has(currentUserId) || pool.captain_id === currentUserId)
  );
  const remainingMeetupRiders = Math.max(0, totalRiders - verifiedCount);
  const isCaptainMeetupExpired =
    status === 'CAPTAIN_CLAIMED' && isCaptainTimedOut && verifiedCount < totalRiders;
  const captainName = formatRiderName(captainRider, currentUserId);
  const captainUpiId = captainRider?.upi_id || '';
  const perRiderFare =
    pool.per_rider_fare ??
    (pool.locked_fare ? Math.round((Number(pool.locked_fare) / Math.max(1, riders.length)) * 100) / 100 : 0);

  const upiDeepLink = captainUpiId
    ? `upi://pay?pa=${encodeURIComponent(captainUpiId)}&pn=${encodeURIComponent(captainName)}&am=${encodeURIComponent(String(perRiderFare))}&cu=INR&tn=${encodeURIComponent(`GatePool-${pool.pool_id}`)}`
    : '';

  const departTwoVotes = pool.depart_two_votes || [];
  const keepWaitingVotes = pool.keep_waiting_votes || [];
  const noShowVotes = Array.isArray(pool.no_show_votes) ? pool.no_show_votes : [];
  const surgeConfirmVotes = pool.surge_confirm_votes || [];
  const reportedUsers = pool.reported_users || [];
  const unverifiedOthers = riders.filter(
    (rider) => rider.user_id !== currentUserId && !verifiedRiderSet.has(rider.user_id)
  );
  const keepWaitingEligibleIds =
    status === 'CAPTAIN_CLAIMED'
      ? riderIds.filter((id) => verifiedRiderSet.has(id) || id === pool.captain_id)
      : riderIds;
  const keepWaitingNeeded = Math.max(1, keepWaitingEligibleIds.length);
  const noShowVotesFor = (targetUserId) =>
    noShowVotes.filter((vote) => vote && vote.target_user_id === targetUserId);
  const noShowVotesNeededFor = (targetUserId) => {
    const eligible =
      status === 'CAPTAIN_CLAIMED'
        ? riderIds.filter(
            (id) =>
              id !== targetUserId &&
              (verifiedRiderSet.has(id) || id === pool.captain_id)
          )
        : riderIds.filter((id) => id !== targetUserId);
    return Math.max(1, eligible.length);
  };
  const hasVotedNoShowFor = (targetUserId) =>
    noShowVotes.some(
      (vote) =>
        vote &&
        vote.voter_id === currentUserId &&
        vote.target_user_id === targetUserId
    );
  const hasVotedDepartTwo = departTwoVotes.includes(currentUserId);
  const hasVotedKeepWaiting = keepWaitingVotes.includes(currentUserId);
  const hasConfirmedSurge = surgeConfirmVotes.includes(currentUserId);

  const handleLeaveRoom = async () => {
    setError('');
    setIsSubmitting(true);
    try {
      await apiCall('/leave-room', {
        method: 'POST',
        body: JSON.stringify({ pool_id: pool.pool_id }),
      });
      onExitedPool();
    } catch (err) {
      setError(err.message || 'Could not leave pool room');
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleDepartTwo = async () => {
    setError('');
    setIsSubmitting(true);
    try {
      const res = await apiCall('/depart-two', {
        method: 'POST',
        body: JSON.stringify({ pool_id: pool.pool_id }),
      });
      if (res.pool) {
        setPool(res.pool);
        onPoolUpdated?.(res.pool);
      }
    } catch (err) {
      setError(err.message || 'Could not record 2-rider vote');
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleKeepWaiting = async () => {
    setError('');
    setIsSubmitting(true);
    try {
      const res = await apiCall('/keep-waiting', {
        method: 'POST',
        body: JSON.stringify({ pool_id: pool.pool_id }),
      });
      if (res.pool) {
        setPool(res.pool);
        onPoolUpdated?.(res.pool);
      }
    } catch (err) {
      setError(err.message || 'Could not extend wait timer');
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleNoShow = async (targetUserId) => {
    if (!targetUserId) return;
    setError('');
    setIsSubmitting(true);
    try {
      const res = await apiCall('/no-show', {
        method: 'POST',
        body: JSON.stringify({
          pool_id: pool.pool_id,
          target_user_id: targetUserId,
        }),
      });
      if (res.pool) {
        setPool(res.pool);
        onPoolUpdated?.(res.pool);
      }
    } catch (err) {
      setError(err.message || 'Could not mark rider as no-show');
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleFitPhotoSelected = async (e) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;

    const allowedTypes = ['image/jpeg', 'image/jpg', 'image/png'];
    if (!allowedTypes.includes(file.type)) {
      setError('Unsupported file format. Please upload a JPG or PNG fit-check photo.');
      return;
    }
    if (file.size > 5 * 1024 * 1024) {
      setError('Fit photo exceeds 5 MB limit. Please upload a smaller image.');
      return;
    }

    setError('');
    setFitPhotoFeedback('');
    setFitPhotoUploading(true);
    try {
      const presign = await apiCall('/upload-url', {
        method: 'POST',
        body: JSON.stringify({
          purpose: 'fit_photo',
          pool_id: pool.pool_id,
          content_type: file.type,
          file_size: file.size,
        }),
      });
      const putRes = await fetch(presign.upload_url, {
        method: 'PUT',
        headers: { 'Content-Type': file.type },
        body: file,
      });
      if (!putRes.ok) {
        throw new Error(`S3 upload failed (${putRes.status}). Please retry.`);
      }
      setPool((prev) => ({
        ...prev,
        riders: (prev?.riders || []).map((rider) =>
          rider.user_id === currentUserId
            ? { ...rider, fit_photo_s3_key: presign.s3_key, fit_photo_url: presign.fit_photo_url }
            : rider
        ),
      }));
      setFitPhotoFeedback('Fit-check photo uploaded. Co-riders can now see your outfit.');
    } catch (err) {
      setError(err.message || 'Could not upload fit-check photo');
    } finally {
      setFitPhotoUploading(false);
    }
  };

  const handleSendChat = async ({ chipKey, text }) => {
    const trimmed = (text || '').trim();
    if (!chipKey && !trimmed) return;
    setError('');
    setChatSending(true);
    try {
      const payload = chipKey
        ? { chip: chipKey, is_chip: true }
        : { text: trimmed, is_chip: false };
      const res = await apiCall(`/pool/${pool.pool_id}/chat`, {
        method: 'POST',
        body: JSON.stringify(payload),
      });
      if (res.pool) {
        setPool(res.pool);
        onPoolUpdated?.(res.pool);
      }
      if (!chipKey) setChatText('');
    } catch (err) {
      setError(err.message || 'Failed to send message');
    } finally {
      setChatSending(false);
    }
  };

  const handleScreenshotSelected = async (e) => {
    const file = e.target.files?.[0];
    e.target.value = '';
    if (!file) return;

    const allowedTypes = ['image/jpeg', 'image/jpg', 'image/png'];
    if (!allowedTypes.includes(file.type)) {
      setError('Unsupported file format. Please upload a JPG or PNG booking screenshot.');
      return;
    }
    if (file.size > 5 * 1024 * 1024) {
      setError('Screenshot exceeds 5 MB limit. Please upload a smaller image.');
      return;
    }

    setError('');
    setIsSubmitting(true);
    try {
      setClaimStep('Getting upload slot...');
      const presign = await apiCall('/upload-url', {
        method: 'POST',
        body: JSON.stringify({
          purpose: 'ride_screenshot',
          content_type: file.type,
          file_size: file.size,
        }),
      });

      setClaimStep('Uploading screenshot to S3...');
      const putRes = await fetch(presign.upload_url, {
        method: 'PUT',
        headers: { 'Content-Type': file.type },
        body: file,
      });
      if (!putRes.ok) {
        throw new Error(`S3 upload failed (${putRes.status}). Please retry.`);
      }

      setClaimStep('Running Textract fare & plate OCR...');
      const claimRes = await apiCall('/claim-captain', {
        method: 'POST',
        body: JSON.stringify({
          pool_id: pool.pool_id,
          s3_key: presign.s3_key,
        }),
      });
      if (claimRes.pool) {
        setPool(claimRes.pool);
        onPoolUpdated?.(claimRes.pool);
        setShowClaimModal(false);
      }
    } catch (err) {
      setError(err.message || 'Could not verify fare — upload booking confirmation screenshot.');
    } finally {
      setClaimStep('');
      setIsSubmitting(false);
    }
  };

  const handleConfirmSurge = async () => {
    setError('');
    setIsSubmitting(true);
    try {
      const res = await apiCall('/claim-captain', {
        method: 'POST',
        body: JSON.stringify({ pool_id: pool.pool_id, action: 'confirm_surge' }),
      });
      if (res.pool) {
        setPool(res.pool);
        onPoolUpdated?.(res.pool);
      }
      await apiCall(`/pool/${pool.pool_id}/chat`, {
        method: 'POST',
        body: JSON.stringify({ chip: 'CONFIRM_SURGE', is_chip: true }),
      }).catch(() => {});
    } catch (err) {
      setError(err.message || 'Could not confirm high surge fare');
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleVerifyMeetup = async (e) => {
    e.preventDefault();
    const cleaned = meetupCodeInput.trim();
    if (!/^\d{4}$/.test(cleaned)) {
      setError('Enter the 4-digit Meetup Code shown by your Captain.');
      return;
    }
    setError('');
    setIsSubmitting(true);
    try {
      const res = await apiCall('/verify-meetup', {
        method: 'POST',
        body: JSON.stringify({
          pool_id: pool.pool_id,
          meetup_code: cleaned,
        }),
      });
      if (res.pool) {
        setPool(res.pool);
        onPoolUpdated?.(res.pool);
        setMeetupCodeInput('');
      }
    } catch (err) {
      setError(err.message || 'Incorrect 4-digit Meetup Code');
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleDriverCancelled = async () => {
    setError('');
    setIsSubmitting(true);
    try {
      const res = await apiCall('/driver-cancelled', {
        method: 'POST',
        body: JSON.stringify({ pool_id: pool.pool_id }),
      });
      if (res.pool) {
        setPool(res.pool);
        onPoolUpdated?.(res.pool);
      }
    } catch (err) {
      setError(err.message || 'Could not revert Captain claim');
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleSettle = async (method) => {
    setError('');
    setIsSubmitting(true);
    try {
      const res = await apiCall('/settle', {
        method: 'POST',
        body: JSON.stringify({
          pool_id: pool.pool_id,
          method,
        }),
      });
      if (res.pool) {
        setPool(res.pool);
        onPoolUpdated?.(res.pool);
      }
    } catch (err) {
      setError(err.message || 'Could not complete settlement');
    } finally {
      setIsSubmitting(false);
    }
  };

  const handleCopyUpi = async () => {
    if (!captainUpiId) return;
    try {
      await navigator.clipboard.writeText(captainUpiId);
      setCopiedUpi(true);
      setTimeout(() => setCopiedUpi(false), 2000);
    } catch {
      setError(`Copy UPI ID manually: ${captainUpiId}`);
    }
  };

  const handleStrike = async (targetUserId, reason) => {
    if (!targetUserId) return;
    setError('');
    setStrikeFeedback('');
    setIsSubmitting(true);
    try {
      const res = await apiCall('/strike', {
        method: 'POST',
        body: JSON.stringify({
          pool_id: pool.pool_id,
          target_user_id: targetUserId,
          reason,
        }),
      });
      if (res.pool) {
        setPool(res.pool);
        onPoolUpdated?.(res.pool);
      }
      setConfirmDispute(false);
      setStrikeFeedback(
        res.banned
          ? `Report recorded (${reason}) — user account suspended.`
          : `Report recorded (${reason}) — strike ${res.strikes}/2 applied.`
      );
    } catch (err) {
      setError(err.message || 'Could not submit report');
    } finally {
      setIsSubmitting(false);
    }
  };

  const seatSlots = Array.from({ length: status === 'MATCHED' ? riders.length : targetSize }, (_, i) => riders[i] || null);

  const renderSeatTracker = () => (
    <div
      className="seat-row"
      style={{ gridTemplateColumns: `repeat(${seatSlots.length}, 1fr)` }}
    >
      {seatSlots.map((slot, idx) =>
        slot ? (
          <div key={slot.user_id || idx}>
            ✓ {formatRiderName(slot, currentUserId)} ({slot.payment_pref || 'UPI'})
          </div>
        ) : (
          <div key={`wait-${idx}`} className="seat-waiting">
            ⧗ WAITING
          </div>
        )
      )}
    </div>
  );

  const renderMeetupProgress = () => (
    <div style={{ marginBottom: '12px' }}>
      <div
        style={{
          display: 'flex',
          justifyContent: 'space-between',
          alignItems: 'center',
          marginBottom: '6px',
        }}
      >
        <span className="label" style={{ marginBottom: 0 }}>Meetup Check-In</span>
        <span
          className="mono"
          style={{
            fontSize: '11px',
            fontWeight: 800,
            color: verifiedCount === totalRiders ? '#15803D' : '#92400E',
          }}
        >
          {verifiedCount}/{totalRiders} VERIFIED
        </span>
      </div>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '6px' }}>
        {riders.map((rider) => {
          const done = verifiedRiderSet.has(rider.user_id);
          return (
            <span
              key={rider.user_id}
              style={{
                background: done ? '#DCFCE7' : '#F7F6F2',
                border: `1.5px solid ${done ? '#15803D' : '#111111'}`,
                borderRadius: '999px',
                padding: '4px 8px',
                fontSize: '10px',
                fontWeight: 800,
                color: done ? '#15803D' : '#525252',
              }}
            >
              {done ? '✓' : '⧗'} {formatRiderName(rider, currentUserId)}
            </span>
          );
        })}
      </div>
    </div>
  );

  const renderFitCheck = (canUpload) => (
    <div className="brutal-card" style={{ padding: '12px', marginBottom: '12px' }}>
      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '8px' }}>
        <div className="label" style={{ marginBottom: 0 }}>Optional Fit Check</div>
        <span className="mono" style={{ fontSize: '10px', fontWeight: 800, color: '#525252' }}>
          VISIBLE TO THIS ROOM ONLY
        </span>
      </div>
      <div style={{ display: 'flex', flexWrap: 'wrap', gap: '8px' }}>
        {riders.map((rider) => (
          <div
            key={rider.user_id}
            style={{
              width: '84px',
              border: '1.5px solid #111111',
              borderRadius: '8px',
              padding: '5px',
              background: '#F7F6F2',
              textAlign: 'center',
            }}
          >
            {rider.fit_photo_url ? (
              <button
                type="button"
                onClick={() =>
                  setExpandedFitPhoto({
                    url: rider.fit_photo_url,
                    name: formatRiderName(rider, currentUserId),
                  })
                }
                aria-label={`Enlarge ${formatRiderName(rider, currentUserId)} fit check photo`}
                style={{
                  display: 'block',
                  width: '100%',
                  padding: 0,
                  border: 'none',
                  background: 'transparent',
                  cursor: 'zoom-in',
                  marginBottom: '4px',
                }}
              >
                <img
                  src={rider.fit_photo_url}
                  alt={`${formatRiderName(rider, currentUserId)} fit check`}
                  style={{
                    width: '100%',
                    height: '68px',
                    objectFit: 'cover',
                    borderRadius: '5px',
                    display: 'block',
                  }}
                  onError={(e) => {
                    e.currentTarget.parentElement.style.display = 'none';
                  }}
                />
              </button>
            ) : (
              <div
                style={{
                  width: '100%',
                  height: '68px',
                  borderRadius: '5px',
                  background: '#FFFFFF',
                  border: '1px dashed #A3A3A3',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  fontSize: '9px',
                  fontWeight: 700,
                  color: '#737373',
                  marginBottom: '4px',
                }}
              >
                NO PHOTO
              </div>
            )}
            <div style={{ fontSize: '9px', fontWeight: 800, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>
              {formatRiderName(rider, currentUserId)}
            </div>
          </div>
        ))}
      </div>
      {canUpload && (
        <>
          <div
            style={{
              display: 'grid',
              gridTemplateColumns: '1fr 1fr',
              gap: '8px',
              marginTop: '8px',
            }}
          >
            <label
              className="brutal-btn"
              style={{
                display: 'block',
                textAlign: 'center',
                background: '#FFFFFF',
                color: '#111111',
                padding: '8px',
                fontSize: '11px',
                cursor: fitPhotoUploading ? 'not-allowed' : 'pointer',
                opacity: fitPhotoUploading ? 0.6 : 1,
              }}
            >
              {fitPhotoUploading ? 'UPLOADING...' : 'GALLERY UPLOAD'}
              <input
                type="file"
                accept="image/jpeg,image/png"
                disabled={fitPhotoUploading}
                onChange={handleFitPhotoSelected}
                style={{ display: 'none' }}
              />
            </label>
            <label
              className="brutal-btn"
              style={{
                display: 'block',
                textAlign: 'center',
                background: '#FFFFFF',
                color: '#111111',
                padding: '8px',
                fontSize: '11px',
                cursor: fitPhotoUploading ? 'not-allowed' : 'pointer',
                opacity: fitPhotoUploading ? 0.6 : 1,
              }}
            >
              {fitPhotoUploading ? 'UPLOADING...' : 'TAKE PHOTO ON SPOT'}
              <input
                type="file"
                accept="image/jpeg,image/png"
                capture="environment"
                disabled={fitPhotoUploading}
                onChange={handleFitPhotoSelected}
                style={{ display: 'none' }}
              />
            </label>
          </div>
          {fitPhotoFeedback && (
            <div style={{ marginTop: '6px', fontSize: '11px', fontWeight: 700, color: '#15803D' }}>
              {fitPhotoFeedback}
            </div>
          )}
        </>
      )}
    </div>
  );

  const renderEphemeralChat = () => {
    const messages = pool.messages || [];
    return (
      <div className="brutal-card chat-box">
        <div className="chat-messages" ref={chatListRef}>
          {messages.length === 0 ? (
            <div style={{ fontSize: '12px', color: '#737373', textAlign: 'center', marginTop: '28px', fontWeight: 600 }}>
              Coordinate at {landmark}. Zero phone numbers shared.
            </div>
          ) : (
            messages.map((msg) => {
              const isMine = msg.sender_id === currentUserId;
              const senderText = isMine
                ? 'YOU'
                : (msg.sender_label || 'RIDER').split('@')[0].toUpperCase();
              return (
                <div key={msg.message_id} className={`msg ${isMine ? 'msg-mine' : ''}`}>
                  <span className="msg-sender">{senderText}</span>
                  {msg.text}
                </div>
              );
            })
          )}
        </div>

        <div>
          <div className="chips">
            {TACTICAL_CHIPS.map((c) => (
              <button
                key={c.key}
                type="button"
                className="chip"
                disabled={chatSending}
                onClick={() => handleSendChat({ chipKey: c.key })}
              >
                {c.label}
              </button>
            ))}
          </div>

          <form
            onSubmit={(e) => {
              e.preventDefault();
              handleSendChat({ text: chatText });
            }}
            style={{ display: 'flex', gap: '6px', marginTop: '8px' }}
          >
            <input
              type="text"
              className="brutal-input"
              style={{ marginBottom: 0, padding: '7px 10px', fontSize: '12px' }}
              placeholder="Message co-riders..."
              maxLength={280}
              value={chatText}
              onChange={(e) => setChatText(e.target.value)}
            />
            <button
              type="submit"
              className="brutal-btn"
              disabled={chatSending || !chatText.trim()}
              style={{
                background: '#111111',
                color: '#F59E0B',
                padding: '0 12px',
                fontSize: '11px',
                borderRadius: '10px',
              }}
            >
              SEND
            </button>
          </form>
        </div>
      </div>
    );
  };

  return (
    <main>
      <div>
        {error && (
          <div
            style={{
              background: '#FEE2E2',
              border: '1.5px solid #DC2626',
              color: '#DC2626',
              padding: '8px 10px',
              borderRadius: '8px',
              fontSize: '12px',
              fontWeight: 700,
              marginBottom: '12px',
            }}
          >
            {error}
          </div>
        )}

        {/* STATUS: 1/3 SEARCHING */}
        {status === 'SEARCHING' && (
          <>
            <div className="brutal-card" style={{ marginBottom: '12px' }}>
              <div className="ticket-top">
                <span style={{ color: '#F59E0B' }}>● 1/{targetSize} SEARCHING</span>
                <span className="mono">{hubLabel}</span>
              </div>
              <div className="ticket-mid">
                <div>
                  <div className="label" style={{ marginBottom: '2px' }}>Departure Gate</div>
                  <div style={{ fontWeight: 800, fontSize: '14px' }}>{pool.gate}</div>
                  <div style={{ fontSize: '11px', color: '#525252', fontWeight: 600, marginTop: '2px' }}>
                    {pool.women_only ? '♀ Women-Only Partition' : 'Any Verified Rider'}
                    {Number(pool.priority) === 1 ? ' · ⚡ Priority Captain' : ''}
                  </div>
                </div>
                <div style={{ textAlign: 'right' }}>
                  <div className="label" style={{ marginBottom: '2px' }}>Queue Timer</div>
                  <span className="mono" style={{ fontSize: '12px', fontWeight: 800, color: '#525252' }}>
                    STARTS AT 2/3
                  </span>
                </div>
              </div>
              {renderSeatTracker()}
            </div>

            <div className="swarm-banner">
              ⏳ Waiting for 2nd rider heading to <b>{hubLabel}</b>. No countdown timer until 2/3 join; leave anytime with <b>0 strikes</b>.
            </div>
          </>
        )}

        {/* STATUS: 2/3 PARTIAL_OPEN */}
        {status === 'PARTIAL_OPEN' && (
          <>
            <div className="brutal-card" style={{ marginBottom: '12px' }}>
              <div className="ticket-top">
                <span style={{ color: '#F59E0B' }}>● 2/{targetSize} PARTIAL ROOM</span>
                <span className="mono" style={{ color: isPartialExpired ? '#FCA5A5' : '#F59E0B' }}>
                  ⏱ {formatCountdown(remainingMs)}
                </span>
              </div>
              <div className="ticket-mid">
                <div>
                  <div className="label" style={{ marginBottom: '2px' }}>Meetup Landmark</div>
                  <div style={{ fontWeight: 800, fontSize: '14px' }}>{landmark}</div>
                  <div style={{ fontSize: '11px', color: '#525252', fontWeight: 600, marginTop: '2px' }}>
                    {hubLabel} · {pool.women_only ? '♀ Women-Only' : 'Any Verified'}
                  </div>
                </div>
                <div style={{ textAlign: 'right' }}>
                  <div className="label" style={{ marginBottom: '2px' }}>50/50 Votes</div>
                  <span className="code-box mono" style={{ fontSize: '16px', padding: '3px 8px' }}>
                    {departTwoVotes.length}/2
                  </span>
                </div>
              </div>
              {renderSeatTracker()}
            </div>

            {isPartialExpired && (
              <div
                className="brutal-card"
                style={{ background: '#FFFBEB', padding: '12px', marginBottom: '12px' }}
              >
                <div style={{ fontWeight: 800, fontSize: '13px', marginBottom: '4px' }}>
                  ⏰ 5:00 Search Timer Expired
                </div>
                <p style={{ fontSize: '12px', color: '#404040', marginBottom: '10px', lineHeight: 1.4 }}>
                  Keep this exact room &amp; chat alive for +5 minutes (both riders must tap), lock a 2-rider 50/50 split now, or vote to mark a rider who has not shown up as a no-show (both riders must agree).
                </p>
                <div style={{ display: 'flex', gap: '8px' }}>
                  <button
                    className="brutal-btn"
                    disabled={isSubmitting || hasVotedKeepWaiting}
                    onClick={handleKeepWaiting}
                    style={{
                      flex: 1,
                      background: '#F59E0B',
                      color: '#111111',
                      padding: '9px',
                      fontSize: '12px',
                    }}
                  >
                    {hasVotedKeepWaiting
                      ? `KEEP WAITING (${keepWaitingVotes.length}/${keepWaitingNeeded})`
                      : 'KEEP WAITING (+5M)'}
                  </button>
                  <button
                    className="brutal-btn"
                    disabled={isSubmitting || hasVotedDepartTwo}
                    onClick={handleDepartTwo}
                    style={{
                      flex: 1,
                      background: '#111111',
                      color: '#FFFFFF',
                      padding: '9px',
                      fontSize: '12px',
                    }}
                  >
                    {hasVotedDepartTwo
                      ? `50/50 VOTED (${departTwoVotes.length}/2)`
                      : 'DEPART WITH 2'}
                  </button>
                </div>
                {unverifiedOthers.length > 0 && (
                  <div style={{ marginTop: '10px', display: 'flex', flexDirection: 'column', gap: '6px' }}>
                    {unverifiedOthers.map((rider) => {
                      const votedForThisTarget = hasVotedNoShowFor(rider.user_id);
                      const targetVotes = noShowVotesFor(rider.user_id);
                      const targetVotesNeeded = noShowVotesNeededFor(rider.user_id);
                      return (
                        <button
                          key={rider.user_id}
                          type="button"
                          className="brutal-btn"
                          disabled={isSubmitting || votedForThisTarget}
                          onClick={() => handleNoShow(rider.user_id)}
                          style={{
                            width: '100%',
                            background: '#FEE2E2',
                            color: '#991B1B',
                            borderColor: '#DC2626',
                            padding: '8px',
                            fontSize: '11px',
                          }}
                        >
                          {votedForThisTarget
                            ? `NO-SHOW VOTE (${targetVotes.length}/${targetVotesNeeded})`
                            : targetVotes.length > 0
                              ? `MARK ${formatRiderName(rider, currentUserId)} NO-SHOW (${targetVotes.length}/${targetVotesNeeded} VOTES)`
                              : `MARK ${formatRiderName(rider, currentUserId)} NO-SHOW & DEPART WITH 2`}
                        </button>
                      );
                    })}
                  </div>
                )}
              </div>
            )}

            {renderEphemeralChat()}
          </>
        )}

        {/* STATUS: MATCHED (3/3 OR LOCKED 2/2) */}
        {status === 'MATCHED' && (
          <>
            <div className="brutal-card">
              <div className="ticket-top">
                <span style={{ color: '#F59E0B' }}>
                  ● {riders.length}/{targetSize} POOL LOCKED
                </span>
                <span className="mono">{hubLabel}</span>
              </div>
              <div className="ticket-mid">
                <div>
                  <div className="label" style={{ marginBottom: '2px' }}>Meetup Landmark</div>
                  <div style={{ fontWeight: 800, fontSize: '14px' }}>{landmark}</div>
                </div>
                <div style={{ textAlign: 'right' }}>
                  <div className="label" style={{ marginBottom: '2px' }}>Meetup Code</div>
                  <span className="code-box mono">{pool.meetup_code || '----'}</span>
                </div>
              </div>
              {renderSeatTracker()}
            </div>

            <div className="swarm-banner">
              ⚡ <b>Multi-App Swarm:</b> All {riders.length} riders ping Rapido, Ola &amp; Uber simultaneously!
            </div>

            {renderFitCheck(true)}

            {renderEphemeralChat()}

            {showClaimModal && (
              <div
                className="brutal-card"
                style={{ background: '#FFFBEB', padding: '12px', marginBottom: '12px' }}
              >
                <div style={{ fontWeight: 800, fontSize: '13px', marginBottom: '4px' }}>
                  📸 Upload Rapido / Ola / Uber Booking Screenshot
                </div>
                <p style={{ fontSize: '12px', color: '#404040', marginBottom: '10px', lineHeight: 1.4 }}>
                  Amazon Textract verifies the fare (₹25–₹250) and vehicle plate before locking your pool. JPG/PNG ≤ 5 MB.
                </p>
                <label
                  className="brutal-btn"
                  style={{
                    display: 'block',
                    textAlign: 'center',
                    background: '#111111',
                    color: '#F59E0B',
                    padding: '10px',
                    fontSize: '12px',
                    cursor: isSubmitting ? 'not-allowed' : 'pointer',
                    opacity: isSubmitting ? 0.6 : 1,
                  }}
                >
                  {claimStep || 'CHOOSE BOOKING SCREENSHOT →'}
                  <input
                    type="file"
                    accept="image/jpeg,image/png"
                    disabled={isSubmitting}
                    onChange={handleScreenshotSelected}
                    style={{ display: 'none' }}
                  />
                </label>
              </div>
            )}
          </>
        )}

        {/* STATUS: CAPTAIN_CLAIMED (PAGE 4 — MEET FIRST, PAYMENT LOCKED) */}
        {status === 'CAPTAIN_CLAIMED' && (
          <>
            <div className="brutal-card" style={{ padding: '14px' }}>
              <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '10px' }}>
                <span className="verified-pill" style={{ borderRadius: '6px' }}>✓ TEXTRACT VERIFIED FARE</span>
                <span className="mono" style={{ fontSize: '11px', fontWeight: 800, color: '#525252' }}>
                  CAPTAIN: {captainName}
                  {captainTimeoutMs !== null ? ` · ⏱ ${formatCountdown(captainTimeoutMs)}` : ''}
                </span>
              </div>

              <div
                style={{
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  padding: '10px 0',
                  borderTop: '2px solid #111',
                  borderBottom: '2px solid #111',
                  marginBottom: '10px',
                }}
              >
                <div>
                  <div className="label" style={{ marginBottom: '2px' }}>Vehicle Plate</div>
                  <span className="plate mono">{pool.vehicle_no || 'VERIFIED'}</span>
                </div>
                <div style={{ textAlign: 'right' }}>
                  <div className="label" style={{ marginBottom: '2px' }}>Your 1/{riders.length}th Share</div>
                  <div className="mono" style={{ fontSize: '30px', fontWeight: 800 }}>₹{perRiderFare}</div>
                  <div style={{ fontSize: '10px', fontWeight: 700, color: '#525252' }}>
                    Total ₹{pool.locked_fare} ÷ {riders.length}
                  </div>
                </div>
              </div>

              <div style={{ fontSize: '12px', fontWeight: 600 }}>
                Auto arriving at <b>{landmark}</b> ({hubLabel}).
              </div>
            </div>

            {pool.surge_required && (
              <div
                className="brutal-card"
                style={{
                  background: pool.surge_confirmed ? '#DCFCE7' : '#FEF3C7',
                  padding: '12px',
                  marginTop: '12px',
                }}
              >
                <div style={{ fontWeight: 800, fontSize: '12px', marginBottom: '4px' }}>
                  {pool.surge_confirmed
                    ? '✓ HIGH SURGE FARE CONFIRMED BY CO-RIDERS'
                    : `⚠️ HIGH SURGE FARE (> ₹130): ₹${pool.locked_fare} TOTAL`}
                </div>
                {!pool.surge_confirmed && (
                  isCaptain ? (
                    <div style={{ fontSize: '12px', color: '#404040', fontWeight: 600 }}>
                      Waiting for co-riders to confirm high surge ({surgeConfirmVotes.length}/{Math.max(1, riders.length - 1)} confirmed).
                    </div>
                  ) : (
                    <button
                      type="button"
                      className="brutal-btn"
                      disabled={isSubmitting || hasConfirmedSurge}
                      onClick={handleConfirmSurge}
                      style={{
                        width: '100%',
                        marginTop: '6px',
                        background: '#F59E0B',
                        color: '#111111',
                        padding: '9px',
                        fontSize: '12px',
                      }}
                    >
                      {hasConfirmedSurge
                        ? '✓ SURGE CONFIRMED (WAITING OTHERS)'
                        : `CONFIRM HIGH SURGE FARE (₹${perRiderFare}/RIDER)`}
                    </button>
                  )
                )}
              </div>
            )}

            {isCaptainMeetupExpired && (
              <div
                className="brutal-card"
                style={{ background: '#FFFBEB', padding: '12px', marginBottom: '12px' }}
              >
                <div style={{ fontWeight: 800, fontSize: '13px', marginBottom: '4px' }}>
                  ⏰ Meetup Timer Expired
                </div>
                {isVerifiedOrCaptain ? (
                  <>
                    <p style={{ fontSize: '12px', color: '#404040', marginBottom: '10px', lineHeight: 1.4 }}>
                      {remainingMeetupRiders} rider{remainingMeetupRiders === 1 ? '' : 's'} still unverified. Keep this room alive for +5 minutes or vote to mark an unverified rider as a no-show (all verified riders must agree).
                    </p>
                    <button
                      type="button"
                      className="brutal-btn"
                      disabled={isSubmitting || hasVotedKeepWaiting}
                      onClick={handleKeepWaiting}
                      style={{
                        width: '100%',
                        background: '#F59E0B',
                        color: '#111111',
                        padding: '9px',
                        fontSize: '12px',
                      }}
                    >
                      {hasVotedKeepWaiting
                        ? `KEEP WAITING (${keepWaitingVotes.length}/${keepWaitingNeeded})`
                        : 'KEEP WAITING (+5M)'}
                    </button>
                    {unverifiedOthers.length > 0 && (
                      <div style={{ marginTop: '10px', display: 'flex', flexDirection: 'column', gap: '6px' }}>
                        {unverifiedOthers.map((rider) => {
                          const votedForThisTarget = hasVotedNoShowFor(rider.user_id);
                          const targetVotes = noShowVotesFor(rider.user_id);
                          const targetVotesNeeded = noShowVotesNeededFor(rider.user_id);
                          return (
                            <button
                              key={rider.user_id}
                              type="button"
                              className="brutal-btn"
                              disabled={isSubmitting || votedForThisTarget}
                              onClick={() => handleNoShow(rider.user_id)}
                              style={{
                                width: '100%',
                                background: '#FEE2E2',
                                color: '#991B1B',
                                borderColor: '#DC2626',
                                padding: '8px',
                                fontSize: '11px',
                              }}
                            >
                              {votedForThisTarget
                                ? `NO-SHOW VOTE (${targetVotes.length}/${targetVotesNeeded})`
                                : targetVotes.length > 0
                                  ? `MARK ${formatRiderName(rider, currentUserId)} NO-SHOW (${targetVotes.length}/${targetVotesNeeded} VOTES)`
                                  : `MARK ${formatRiderName(rider, currentUserId)} NO-SHOW & DEPART WITH 2`}
                            </button>
                          );
                        })}
                      </div>
                    )}
                  </>
                  ) : (
                    <div
                      style={{
                        background: '#FEE2E2',
                        border: '1.5px solid #DC2626',
                        borderRadius: '8px',
                        padding: '9px 10px',
                        color: '#991B1B',
                        fontSize: '12px',
                        fontWeight: 700,
                        lineHeight: 1.4,
                      }}
                    >
                      ⚠️ Meetup timer expired. Enter the 4-digit Meetup Code immediately or use Leave Room (0 Strikes) below so you aren&apos;t removed as a no-show.
                    </div>
                  )}
                  <button
                    type="button"
                    className="brutal-btn"
                    disabled={isSubmitting}
                    onClick={handleLeaveRoom}
                    style={{
                      width: '100%',
                      marginTop: '10px',
                      background: '#FFFFFF',
                      color: '#DC2626',
                      borderColor: '#DC2626',
                      padding: '9px',
                      fontSize: '12px',
                      fontWeight: 800,
                    }}
                  >
                    {isSubmitting ? 'LEAVING...' : 'Leave Room (0 Strikes)'}
                  </button>
                </div>
              )}

            <div className="brutal-card lock-box" style={{ marginBottom: '12px' }}>
              <div style={{ fontWeight: 800, fontSize: '14px', marginBottom: '10px' }}>
                🔒 MEET AT GATE TO UNLOCK PAYMENT
              </div>

              {renderMeetupProgress()}

              {isCaptain ? (
                <div>
                  <p style={{ fontSize: '12px', color: '#404040', lineHeight: 1.4, marginBottom: '10px' }}>
                    Payment stays locked until all {totalRiders} riders check in at <b>{landmark}</b>. Share this code — you are auto-counted once a co-rider verifies:
                  </p>
                  <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                    <span className="label" style={{ marginBottom: 0 }}>Share Meetup Code</span>
                    <span className="code-box mono">{pool.meetup_code || '----'}</span>
                  </div>
                  {hasVerifiedMeetup && (
                    <div
                      style={{
                        marginTop: '10px',
                        background: '#DCFCE7',
                        border: '1.5px solid #15803D',
                        borderRadius: '8px',
                        padding: '9px 10px',
                        color: '#15803D',
                        fontSize: '12px',
                        fontWeight: 800,
                      }}
                    >
                      {remainingMeetupRiders > 0
                        ? `✓ YOU'RE CHECKED IN — WAITING FOR ${remainingMeetupRiders} CO-RIDER${remainingMeetupRiders === 1 ? '' : 'S'}`
                        : '✓ ALL RIDERS CHECKED IN — FINALIZING ROOM...'}
                    </div>
                  )}
                </div>
              ) : hasVerifiedMeetup ? (
                <div
                  style={{
                    background: '#DCFCE7',
                    border: '1.5px solid #15803D',
                    borderRadius: '8px',
                    padding: '10px',
                  }}
                >
                  <div style={{ color: '#15803D', fontSize: '13px', fontWeight: 800, marginBottom: '4px' }}>
                    ✓ YOU&apos;RE CHECKED IN
                  </div>
                  <p style={{ fontSize: '12px', color: '#166534', fontWeight: 600, lineHeight: 1.4, margin: 0 }}>
                    {remainingMeetupRiders > 0
                      ? `Waiting for ${remainingMeetupRiders} more rider${remainingMeetupRiders === 1 ? '' : 's'} to enter the 4-digit Meetup Code at ${landmark}. Payment unlocks only when everyone is verified.`
                      : 'All riders are checked in — finalizing the room...'}
                  </p>
                </div>
              ) : (
                <form onSubmit={handleVerifyMeetup}>
                  <p style={{ fontSize: '12px', color: '#404040', lineHeight: 1.4 }}>
                    Never pay before meeting your co-riders and seeing the auto. Enter Captain {captainName}&apos;s 4-digit Meetup Code at the gate:
                  </p>
                  <div className="code-input-row">
                    <input
                      type="text"
                      inputMode="numeric"
                      value={meetupCodeInput}
                      onChange={(e) => setMeetupCodeInput(e.target.value.replace(/\D/g, '').slice(0, 4))}
                      placeholder="0000"
                      maxLength={4}
                      className="code-input mono"
                    />
                    <button
                      type="submit"
                      className="brutal-btn dark-btn"
                      disabled={isSubmitting || meetupCodeInput.length !== 4}
                    >
                      {isSubmitting ? 'VERIFYING...' : 'VERIFY MEETUP →'}
                    </button>
                  </div>
                </form>
              )}
            </div>

            {renderFitCheck(true)}

            {renderEphemeralChat()}
          </>
        )}

        {/* STATUS: MEETUP_VERIFIED / SETTLED (PAGE 5 — PAY-BEFORE-YOU-SIT) */}
        {(status === 'MEETUP_VERIFIED' || status === 'SETTLED') && (
          <>
            <div className="brutal-card green-card">
              <div className="mono" style={{ fontSize: '11px', fontWeight: 800, opacity: 0.9 }}>
                ● MEETUP VERIFIED AT GATE
              </div>
              <h2 style={{ fontSize: '20px', fontWeight: 800, margin: '4px 0' }}>
                All {riders.length} Riders Present!
              </h2>
              <p style={{ fontSize: '12px', lineHeight: 1.4, opacity: 0.95 }}>
                Vehicle <b className="mono">{pool.vehicle_no || 'VERIFIED'}</b> is at <b>{landmark}</b>.{' '}
                {isCaptain
                  ? 'Confirm co-rider transfers before boarding.'
                  : `Complete your ₹${perRiderFare} transfer and show the green tick before boarding.`}
              </p>
            </div>

            {renderFitCheck(false)}

            {strikeFeedback && (
              <div
                style={{
                  background: '#FEF3C7',
                  border: '1.5px solid #111111',
                  color: '#111111',
                  padding: '8px 10px',
                  borderRadius: '8px',
                  fontSize: '12px',
                  fontWeight: 700,
                  marginBottom: '12px',
                }}
              >
                {strikeFeedback}
              </div>
            )}

            {/* CO-RIDER SETTLEMENT FLOW */}
            {!isCaptain && (
              <div className="brutal-card pay-card">
                {meRider?.paid ? (
                  <>
                    <div
                      style={{
                        display: 'inline-block',
                        background: '#DCFCE7',
                        color: '#15803D',
                        border: '2px solid #15803D',
                        borderRadius: '999px',
                        padding: '4px 12px',
                        fontSize: '12px',
                        fontWeight: 800,
                        marginBottom: '8px',
                      }}
                    >
                      ✓ BOARDING PASS UNLOCKED
                    </div>
                    <div className="big-fare mono" style={{ color: '#15803D' }}>
                      ₹{Number(perRiderFare).toFixed(2)}
                    </div>
                    <p style={{ fontSize: '12px', fontWeight: 700, color: '#262626', marginBottom: '14px' }}>
                      Paid via <b>{meRider.payment_method || 'UPI'}</b> to Captain {captainName}. Show this green screen &amp; board!
                    </p>
                    <button
                      type="button"
                      className="brutal-btn primary-cta"
                      onClick={onExitedPool}
                    >
                      DONE — BACK TO DISPATCH →
                    </button>
                  </>
                ) : (
                  <>
                    <div className="label">Pay Captain {captainName}</div>
                    <div className="big-fare mono">₹{Number(perRiderFare).toFixed(2)}</div>
                    <div className="mono" style={{ fontSize: '11px', color: '#525252', wordBreak: 'break-all' }}>
                      {captainUpiId ? `upi://pay?pa=${captainUpiId}&am=${perRiderFare}` : 'Pay via UPI or Cash at gate'}
                    </div>

                    {upiDeepLink ? (
                      <a
                        href={upiDeepLink}
                        onClick={() => setShowUpiFallback(true)}
                        className="brutal-btn upi-link-btn"
                      >
                        PAY ₹{perRiderFare} VIA UPI APP →
                      </a>
                    ) : (
                      <button
                        type="button"
                        onClick={() => setShowUpiFallback(true)}
                        className="brutal-btn upi-link-btn"
                        style={{ width: '100%' }}
                      >
                        SHOW CAPTAIN UPI / CASH DETAILS →
                      </button>
                    )}

                    {(showUpiFallback || !upiDeepLink) && (
                      <div
                        style={{
                          background: '#FFFBEB',
                          border: '1.5px solid #111111',
                          borderRadius: '10px',
                          padding: '10px',
                          marginBottom: '10px',
                          textAlign: 'left',
                        }}
                      >
                        <div className="label" style={{ marginBottom: '4px' }}>
                          Desktop / Manual UPI Fallback
                        </div>
                        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', gap: '8px' }}>
                          <div>
                            <div className="mono" style={{ fontSize: '13px', fontWeight: 800 }}>
                              {captainUpiId || 'No UPI ID saved on profile'}
                            </div>
                            <div style={{ fontSize: '11px', color: '#525252', fontWeight: 600 }}>
                              Amount: ₹{perRiderFare}
                            </div>
                          </div>
                          {captainUpiId && (
                            <button
                              type="button"
                              className="brutal-btn"
                              onClick={handleCopyUpi}
                              style={{
                                background: '#111111',
                                color: '#F59E0B',
                                padding: '6px 10px',
                                fontSize: '11px',
                                borderRadius: '8px',
                              }}
                            >
                              {copiedUpi ? '✓ COPIED' : 'COPY UPI'}
                            </button>
                          )}
                        </div>
                      </div>
                    )}

                    <div style={{ display: 'flex', flexDirection: 'column', gap: '8px', marginTop: '6px' }}>
                      <button
                        type="button"
                        className="brutal-btn"
                        disabled={isSubmitting}
                        onClick={() => handleSettle('UPI')}
                        style={{
                          width: '100%',
                          background: '#F7F6F2',
                          color: '#111111',
                          padding: '11px',
                          fontSize: '12px',
                        }}
                      >
                        {isSubmitting ? 'CONFIRMING...' : '✓ I HAVE PAID — SHOW BOARDING PASS'}
                      </button>

                      <button
                        type="button"
                        className="brutal-btn"
                        disabled={isSubmitting}
                        onClick={() => handleSettle('CASH')}
                        style={{
                          width: '100%',
                          background: '#FFFFFF',
                          color: '#111111',
                          padding: '10px',
                          fontSize: '12px',
                        }}
                      >
                        💵 HAND ₹{perRiderFare} CASH AT GATE
                      </button>

                      {!showUpiFallback && upiDeepLink && (
                        <button
                          type="button"
                          className="secondary-link"
                          onClick={() => setShowUpiFallback(true)}
                        >
                          On desktop? Copy Captain&apos;s UPI ID manually
                        </button>
                      )}
                    </div>
                  </>
                )}
              </div>
            )}

            {/* CAPTAIN SETTLEMENT & STRIKE TRACKER */}
            {isCaptain && (
              <div className="brutal-card" style={{ padding: '14px' }}>
                <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: '10px' }}>
                  <div className="label" style={{ marginBottom: 0 }}>Co-Rider Settlement Tracker</div>
                  <span className="mono" style={{ fontSize: '11px', fontWeight: 800 }}>
                    ₹{perRiderFare} EACH
                  </span>
                </div>

                <div style={{ display: 'flex', flexDirection: 'column', gap: '8px' }}>
                  {coRiders.map((rider) => {
                    const isReported = reportedUsers.includes(rider.user_id);
                    return (
                      <div
                        key={rider.user_id}
                        style={{
                          display: 'flex',
                          justifyContent: 'space-between',
                          alignItems: 'center',
                          padding: '9px 10px',
                          border: '1.5px solid #111111',
                          borderRadius: '8px',
                          background: rider.paid ? '#DCFCE7' : '#F7F6F2',
                        }}
                      >
                        <div>
                          <div style={{ fontWeight: 800, fontSize: '13px' }}>
                            {formatRiderName(rider, currentUserId)}
                          </div>
                          <div className="mono" style={{ fontSize: '11px', fontWeight: 700, color: rider.paid ? '#15803D' : '#92400E' }}>
                            {rider.paid
                              ? `✓ PAID (${rider.payment_method || 'UPI'})`
                              : `⧗ UNPAID (${rider.payment_pref || 'UPI'})`}
                          </div>
                        </div>

                        {!rider.paid && (
                          <button
                            type="button"
                            disabled={isSubmitting || isReported}
                            onClick={() => handleStrike(rider.user_id, 'NO_SHOW')}
                            className="brutal-btn"
                            style={{
                              background: isReported ? '#E5E5E5' : '#FEE2E2',
                              color: isReported ? '#525252' : '#DC2626',
                              borderColor: isReported ? '#737373' : '#DC2626',
                              padding: '6px 9px',
                              fontSize: '11px',
                              borderRadius: '8px',
                            }}
                          >
                            {isReported ? '✓ FLAGGED' : 'FLAG UNPAID SHARE'}
                          </button>
                        )}
                      </div>
                    );
                  })}
                </div>

                {status === 'SETTLED' && (
                  <button
                    type="button"
                    className="brutal-btn primary-cta"
                    style={{ marginTop: '12px' }}
                    onClick={onExitedPool}
                  >
                    ✓ ALL PAID — DONE &amp; BACK TO DISPATCH →
                  </button>
                )}
              </div>
            )}
          </>
        )}
      </div>

      {/* FOOTER CTAs */}
      <div className="footer-cta">
        {status === 'SEARCHING' && (
          <button
            className="brutal-btn primary-cta"
            style={{ background: '#FFFFFF' }}
            disabled={isSubmitting}
            onClick={handleLeaveRoom}
          >
            {isSubmitting ? 'CANCELLING...' : 'CANCEL SEARCH (0 STRIKES)'}
          </button>
        )}

        {status === 'PARTIAL_OPEN' && (
          <>
            <button
              className="brutal-btn primary-cta"
              disabled={isSubmitting || hasVotedDepartTwo}
              onClick={handleDepartTwo}
            >
              {hasVotedDepartTwo
                ? `VOTED: DEPART WITH 2 (${departTwoVotes.length}/2 WAITING)`
                : 'VOTE: DEPART WITH 2 (50/50)'}
            </button>
            <button
              className="secondary-link"
              disabled={isSubmitting}
              onClick={handleLeaveRoom}
            >
              Leave Room (0 Strikes)
            </button>
          </>
        )}

        {status === 'MATCHED' && (
          <>
            <button
              className="brutal-btn primary-cta"
              disabled={isSubmitting}
              onClick={() => setShowClaimModal((v) => !v)}
            >
              {showClaimModal ? 'HIDE SCREENSHOT UPLOAD' : 'I GOT A DRIVER — CLAIM CAPTAIN'}
            </button>
            <button
              className="secondary-link"
              disabled={isSubmitting}
              onClick={handleLeaveRoom}
            >
              Leave Room (0 Strikes)
            </button>
          </>
        )}

        {status === 'CAPTAIN_CLAIMED' && (
          <div>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <button
                type="button"
                disabled={isSubmitting || (!isCaptain && !isCaptainTimedOut)}
                onClick={handleDriverCancelled}
                style={{
                  background: 'none',
                  border: 'none',
                  color: '#DC2626',
                  fontWeight: 800,
                  fontSize: '12px',
                  textDecoration: 'underline',
                  cursor: isCaptain || isCaptainTimedOut ? 'pointer' : 'not-allowed',
                  opacity: isCaptain || isCaptainTimedOut ? 1 : 0.55,
                }}
              >
                {isCaptain
                  ? '⚠️ Driver Cancelled — Re-Swarm Pool'
                  : isCaptainTimedOut
                    ? '⚠️ Captain No-Show — Re-Swarm Pool'
                    : `⚠️ Re-Swarm Available in ${formatCountdown(captainTimeoutMs || 0)}`}
              </button>

              {!isCaptain && !reportedUsers.includes(pool.captain_id) ? (
                <button
                  type="button"
                  disabled={isSubmitting}
                  onClick={() => setConfirmDispute((v) => !v)}
                  style={{
                    background: 'none',
                    border: 'none',
                    fontSize: '11px',
                    fontWeight: 800,
                    color: '#525252',
                    textDecoration: 'underline',
                    cursor: 'pointer',
                  }}
                >
                  Dispute Fare
                </button>
              ) : (
                <span style={{ fontSize: '11px', fontWeight: 700, color: '#525252' }}>
                  Payment Locked
                </span>
              )}
            </div>

            {confirmDispute && !isCaptain && (
              <div
                style={{
                  marginTop: '8px',
                  padding: '8px 10px',
                  background: '#FEE2E2',
                  border: '1.5px solid #DC2626',
                  borderRadius: '8px',
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  gap: '8px',
                }}
              >
                <span style={{ fontSize: '11px', fontWeight: 700, color: '#991B1B' }}>
                  Report fare fraud? Instant ban on Captain.
                </span>
                <button
                  type="button"
                  disabled={isSubmitting}
                  onClick={() => handleStrike(pool.captain_id, 'FARE_FRAUD')}
                  className="brutal-btn"
                  style={{
                    background: '#DC2626',
                    color: '#FFFFFF',
                    padding: '5px 10px',
                    fontSize: '11px',
                    borderRadius: '6px',
                  }}
                >
                  CONFIRM DISPUTE
                </button>
              </div>
            )}

            {isCaptainTimedOut && !isCaptainMeetupExpired && (
              <button
                type="button"
                disabled={isSubmitting}
                onClick={handleLeaveRoom}
                style={{
                  marginTop: '10px',
                  width: '100%',
                  background: 'none',
                  border: 'none',
                  color: '#DC2626',
                  fontWeight: 800,
                  fontSize: '12px',
                  textDecoration: 'underline',
                  cursor: isSubmitting ? 'not-allowed' : 'pointer',
                }}
              >
                {isSubmitting ? 'LEAVING...' : 'Leave Room (0 Strikes)'}
              </button>
            )}
          </div>
        )}

        {(status === 'MEETUP_VERIFIED' || status === 'SETTLED') && (
          <div>
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', fontSize: '11px', fontWeight: 700, color: '#525252' }}>
              <span>Auto-destructs in 15 mins · Zero phone numbers shared</span>
              {!isCaptain && !reportedUsers.includes(pool.captain_id) && (
                <button
                  type="button"
                  disabled={isSubmitting}
                  onClick={() => setConfirmDispute((v) => !v)}
                  style={{
                    background: 'none',
                    border: 'none',
                    fontSize: '11px',
                    fontWeight: 800,
                    color: '#DC2626',
                    textDecoration: 'underline',
                    cursor: 'pointer',
                  }}
                >
                  Dispute Fare
                </button>
              )}
            </div>

            {confirmDispute && !isCaptain && (
              <div
                style={{
                  marginTop: '8px',
                  padding: '8px 10px',
                  background: '#FEE2E2',
                  border: '1.5px solid #DC2626',
                  borderRadius: '8px',
                  display: 'flex',
                  justifyContent: 'space-between',
                  alignItems: 'center',
                  gap: '8px',
                }}
              >
                <span style={{ fontSize: '11px', fontWeight: 700, color: '#991B1B' }}>
                  Report fare fraud? Instant ban on Captain.
                </span>
                <button
                  type="button"
                  disabled={isSubmitting}
                  onClick={() => handleStrike(pool.captain_id, 'FARE_FRAUD')}
                  className="brutal-btn"
                  style={{
                    background: '#DC2626',
                    color: '#FFFFFF',
                    padding: '5px 10px',
                    fontSize: '11px',
                    borderRadius: '6px',
                  }}
                >
                  CONFIRM DISPUTE
                </button>
              </div>
            )}
          </div>
        )}
      </div>

      {expandedFitPhoto && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label={`${expandedFitPhoto.name} fit check photo`}
          onClick={() => setExpandedFitPhoto(null)}
          style={{
            position: 'fixed',
            inset: 0,
            zIndex: 1000,
            background: 'rgba(0, 0, 0, 0.85)',
            display: 'flex',
            flexDirection: 'column',
            alignItems: 'center',
            justifyContent: 'center',
            padding: '16px',
          }}
        >
          <div
            onClick={(e) => e.stopPropagation()}
            style={{
              width: 'min(94vw, 640px)',
              display: 'flex',
              justifyContent: 'space-between',
              alignItems: 'center',
              marginBottom: '10px',
              gap: '10px',
            }}
          >
            <span style={{ color: '#FFFFFF', fontSize: '13px', fontWeight: 800 }}>
              {expandedFitPhoto.name} · Fit Check
            </span>
            <button
              type="button"
              className="brutal-btn"
              onClick={() => setExpandedFitPhoto(null)}
              style={{
                background: '#F59E0B',
                color: '#111111',
                padding: '6px 12px',
                fontSize: '11px',
              }}
            >
              SHRINK PHOTO
            </button>
          </div>
          <img
            src={expandedFitPhoto.url}
            alt={`${expandedFitPhoto.name} fit check enlarged`}
            onClick={(e) => e.stopPropagation()}
            style={{
              maxWidth: '94vw',
              maxHeight: '80vh',
              width: 'auto',
              height: 'auto',
              objectFit: 'contain',
              borderRadius: '10px',
              border: '2px solid #FFFFFF',
              background: '#111111',
              display: 'block',
            }}
          />
        </div>
      )}
    </main>
  );
}
