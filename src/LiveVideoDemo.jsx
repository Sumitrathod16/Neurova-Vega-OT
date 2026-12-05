import React, { useEffect, useRef, useState } from 'react';
import { AlertTriangle, Check, CircleStop, LoaderCircle, Play, Upload } from 'lucide-react';

const apiBaseUrl = import.meta.env.VITE_API_BASE_URL || 'http://127.0.0.1:8000';
const uploadChunkSize = 6 * 1024 * 1024;
const maxVideoSize = 512 * 1024 * 1024;

async function getErrorMessage(response) {
  try {
    const body = await response.json();
    return body.detail || `Request failed (${response.status}).`;
  } catch {
    return `Request failed (${response.status}).`;
  }
}

function getVideoMimeType(file) {
  const extension = file.name.split('.').pop()?.toLowerCase();
  if (file.type === 'video/mp4' || extension === 'mp4') return 'video/mp4';
  if (file.type === 'video/webm' || extension === 'webm') return 'video/webm';
  return '';
}

function formatOffset(seconds) {
  const total = Math.max(0, Math.floor(seconds));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const remainder = total % 60;
  return [hours, minutes, remainder].map((value) => String(value).padStart(2, '0')).join(':');
}

function LiveVideoDemo({ onEvidence, onSessionChange, onActiveChange, disabled = false }) {
  const [file, setFile] = useState(null);
  const [videoUrl, setVideoUrl] = useState('');
  const [sessionId, setSessionId] = useState('');
  const [active, setActive] = useState(false);
  const [busy, setBusy] = useState(false);
  const [progress, setProgress] = useState(0);
  const [status, setStatus] = useState('Choose a synthetic operation video to begin.');
  const [error, setError] = useState('');
  const videoRef = useRef(null);
  const canvasRef = useRef(null);
  const timerRef = useRef(null);
  const frameBusyRef = useRef(false);
  const onEvidenceRef = useRef(onEvidence);

  onEvidenceRef.current = onEvidence;

  useEffect(() => {
    const savedSessionId = window.localStorage.getItem('neurova:last-video-session');
    if (!savedSessionId) return undefined;
    let disposed = false;
    const restore = async () => {
      try {
        const recordingResponse = await fetch(`${apiBaseUrl}/api/live-sessions/${savedSessionId}/recording`);
        if (!recordingResponse.ok) throw new Error(await getErrorMessage(recordingResponse));
        if (disposed) return;
        setVideoUrl(`${apiBaseUrl}/api/live-sessions/${savedSessionId}/recording`);
        setSessionId(savedSessionId);
        onSessionChange(savedSessionId);
        setStatus('Saved operation video restored.');
      } catch {
        if (!disposed) window.localStorage.removeItem('neurova:last-video-session');
      }
    };
    restore();
    return () => { disposed = true; };
  }, []);

  useEffect(() => {
    if (!sessionId) return undefined;
    let disposed = false;
    let cursor = 0;
    const poll = async () => {
      try {
        const response = await fetch(`${apiBaseUrl}/api/live-sessions/${sessionId}/events?after=${cursor}`);
        if (!response.ok) throw new Error(await getErrorMessage(response));
        const result = await response.json();
        if (disposed) return;
        result.events.forEach((event) => {
          cursor = Math.max(cursor, event.index);
          onEvidenceRef.current(event);
        });
        if (result.agent_error) setError(result.agent_error);
      } catch (pollError) {
        if (!disposed) setError(pollError.message || 'Could not receive local agent updates.');
      }
    };
    poll();
    const timer = window.setInterval(poll, 1200);
    return () => {
      disposed = true;
      window.clearInterval(timer);
    };
  }, [sessionId]);

  useEffect(() => {
    if (!active || !sessionId) return undefined;
    const submitCurrentFrame = async () => {
      const video = videoRef.current;
      const canvas = canvasRef.current;
      if (!video || !canvas || video.paused || video.ended ||
        video.readyState < HTMLMediaElement.HAVE_CURRENT_DATA || frameBusyRef.current) return;
      frameBusyRef.current = true;
      try {
        const width = 640;
        const height = Math.max(1, Math.round(width * video.videoHeight / video.videoWidth));
        canvas.width = width;
        canvas.height = height;
        canvas.getContext('2d').drawImage(video, 0, 0, width, height);
        const frame = await new Promise((resolve) => canvas.toBlob(resolve, 'image/jpeg', 0.68));
        if (!frame) throw new Error('Could not sample the current video frame.');
        const query = new URLSearchParams({
          captured_at: new Date().toISOString(),
          media_time_seconds: video.currentTime.toFixed(3),
        });
        const response = await fetch(
          `${apiBaseUrl}/api/live-sessions/${sessionId}/frames?${query.toString()}`,
          { method: 'POST', headers: { 'Content-Type': 'image/jpeg' }, body: frame },
        );
        if (!response.ok) throw new Error(await getErrorMessage(response));
        setStatus(`Local model reviewing video · ${formatOffset(video.currentTime)}`);
      } catch (frameError) {
        setError(frameError.message || 'Frame analysis request failed.');
      } finally {
        frameBusyRef.current = false;
      }
    };
    timerRef.current = window.setInterval(submitCurrentFrame, 2000);
    submitCurrentFrame();
    return () => window.clearInterval(timerRef.current);
  }, [active, sessionId]);

  useEffect(() => () => {
    window.clearInterval(timerRef.current);
    if (videoUrl.startsWith('blob:')) URL.revokeObjectURL(videoUrl);
  }, [videoUrl]);

  const handleFile = (event) => {
    const selected = event.target.files?.[0];
    if (!selected) return;
    setError('');
    setProgress(0);
    if (!getVideoMimeType(selected)) {
      setFile(null);
      setError('Choose an MP4 or WebM video file.');
      event.target.value = '';
      return;
    }
    if (selected.size > maxVideoSize) {
      setFile(null);
      setError('Video exceeds the 512 MB prototype limit.');
      event.target.value = '';
      return;
    }
    if (selected.size === 0) {
      setFile(null);
      setError('The selected video file is empty.');
      event.target.value = '';
      return;
    }
    setFile(selected);
    setVideoUrl(URL.createObjectURL(selected));
    setSessionId('');
    setStatus(`${selected.name} · ${(selected.size / (1024 * 1024)).toFixed(1)} MB`);
  };

  const startVideoAgent = async () => {
    if (!file) return;
    setBusy(true);
    setError('');
    setProgress(0);
    setStatus('Checking local model connection…');
    let createdSession;
    try {
      const healthResponse = await fetch(`${apiBaseUrl}/api/health/agent`);
      if (!healthResponse.ok) throw new Error(await getErrorMessage(healthResponse));
      const health = await healthResponse.json();
      const createResponse = await fetch(`${apiBaseUrl}/api/live-sessions`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mime_type: getVideoMimeType(file), filename: file.name }),
      });
      if (!createResponse.ok) throw new Error(await getErrorMessage(createResponse));
      createdSession = await createResponse.json();
      setSessionId(createdSession.session_id);
      onSessionChange(createdSession.session_id);
      window.localStorage.setItem('neurova:last-video-session', createdSession.session_id);

      const totalChunks = Math.ceil(file.size / uploadChunkSize);
      for (let sequence = 0; sequence < totalChunks; sequence += 1) {
        const videoChunk = file.slice(sequence * uploadChunkSize, (sequence + 1) * uploadChunkSize);
        const response = await fetch(
          `${apiBaseUrl}/api/live-sessions/${createdSession.session_id}/chunks?sequence=${sequence}`,
          { method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: videoChunk },
        );
        if (!response.ok) throw new Error(await getErrorMessage(response));
        setProgress(Math.round(((sequence + 1) / totalChunks) * 100));
        setStatus(`Saving video locally · ${Math.round(((sequence + 1) / totalChunks) * 100)}%`);
      }

      setActive(true);
      onActiveChange(true);
      if (videoRef.current) {
        videoRef.current.currentTime = 0;
        try {
          await videoRef.current.play();
        } catch (playError) {
          if (playError.name !== 'NotAllowedError') throw playError;
          setStatus('Video saved. Press play on the video to begin live review.');
          return;
        }
      }
      setStatus(`Playing video · ${health.vision_model} is reviewing sampled frames`);
    } catch (startError) {
      if (createdSession) {
        try {
          await fetch(`${apiBaseUrl}/api/live-sessions/${createdSession.session_id}/stop`, { method: 'POST' });
        } catch (stopError) {
          console.error('Could not stop the incomplete video session.', stopError);
        }
      }
      setError(startError.message || 'Could not start video analysis.');
      setStatus('Video analysis did not start');
    } finally {
      setBusy(false);
    }
  };

  const stopVideoAgent = async () => {
    window.clearInterval(timerRef.current);
    videoRef.current?.pause();
    setActive(false);
    onActiveChange(false);
    if (!sessionId) return;
    setStatus('Finishing local analysis…');
    try {
      const response = await fetch(`${apiBaseUrl}/api/live-sessions/${sessionId}/stop`, { method: 'POST' });
      if (!response.ok) throw new Error(await getErrorMessage(response));
      setStatus('Video saved locally · review the flagged timeline chunks.');
    } catch (stopError) {
      setError(stopError.message || 'Could not finish local video analysis.');
      setStatus('Could not finish analysis');
    }
  };

  return (
    <div className="video-demo">
      <div className="video-demo-heading">
        <div><span className="eyebrow">Judge demo · local analysis</span><strong>Play an operation video with live AI review</strong></div>
        <label className="upload-button">
          <Upload size={14} /> Choose video
          <input type="file" accept="video/mp4,video/webm,.mp4,.webm" onChange={handleFile} disabled={active || busy} />
        </label>
      </div>
      {videoUrl ? (
        <video
          ref={videoRef}
          className="media-player video-demo-player"
          src={videoUrl}
          controls
          playsInline
          onPlay={() => {
            if (active) setStatus('Playback active · local model reviewing sampled frames.');
          }}
          onEnded={stopVideoAgent}
        />
      ) : (
        <div className="video-demo-placeholder">
          <Upload size={20} />
          <strong>Select an MP4 or WebM operation video</strong>
          <span>The video plays here while the local agent reviews sampled frames and the chatbot responds.</span>
        </div>
      )}
      {active && <div className="video-agent-live"><i /> Live review · video offset {formatOffset(videoRef.current?.currentTime || 0)}</div>}
      {file && <div className="video-file-detail">{file.name} · {(file.size / (1024 * 1024)).toFixed(1)} MB · saved to this machine before analysis</div>}
      {(busy || progress > 0) && (
        <div className="video-upload-progress" role="status">
          <span style={{ width: `${progress}%` }} />
        </div>
      )}
      <div className="video-demo-controls">
        <button className={active ? 'stop-capture-button' : 'start-capture-button'} disabled={busy || active || disabled || !file} onClick={startVideoAgent}>
          {busy ? <LoaderCircle size={15} className="capture-spinner" /> : <Play size={15} />}
          {busy ? 'Preparing video…' : 'Start video + live agent'}
        </button>
        {active && <button className="stop-capture-button" onClick={stopVideoAgent}><CircleStop size={15} /> Stop analysis</button>}
        <span className={active ? 'capture-status is-live' : 'capture-status'}>{status}</span>
      </div>
      <p className="video-demo-safety"><AlertTriangle size={13} /> Synthetic/de-identified footage only. The local model produces unverified visual notes, not clinical advice. This demo does not analyze audio.</p>
      {error && <p className="capture-error" role="alert">{error}</p>}
      <canvas ref={canvasRef} className="capture-canvas" aria-hidden="true" />
      <div className="video-demo-ready"><Check size={13} /> Video frames and chatbot requests stay on the configured loopback model.</div>
    </div>
  );
}

export default LiveVideoDemo;