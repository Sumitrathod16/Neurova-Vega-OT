import React, { useEffect, useRef, useState } from 'react';
import { Camera, CircleStop, LoaderCircle, Mic, ShieldAlert } from 'lucide-react';

const apiBaseUrl = import.meta.env.VITE_API_BASE_URL || 'http://127.0.0.1:8000';
const procedureStages = ['Preparation', 'Approach', 'Bone preparation', 'Implantation', 'Closure'];
const audioChunkDurationSeconds = 8;

function encodeWav(samples, sampleRate) {
  const targetRate = 16000;
  const targetLength = Math.floor(samples.length * targetRate / sampleRate);
  const buffer = new ArrayBuffer(44 + targetLength * 2);
  const view = new DataView(buffer);
  const writeText = (offset, text) => {
    for (let index = 0; index < text.length; index += 1) view.setUint8(offset + index, text.charCodeAt(index));
  };
  writeText(0, 'RIFF');
  view.setUint32(4, 36 + targetLength * 2, true);
  writeText(8, 'WAVE');
  writeText(12, 'fmt ');
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, targetRate, true);
  view.setUint32(28, targetRate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  writeText(36, 'data');
  view.setUint32(40, targetLength * 2, true);
  for (let index = 0; index < targetLength; index += 1) {
    const position = index * sampleRate / targetRate;
    const left = Math.floor(position);
    const fraction = position - left;
    const interpolated = samples[left] * (1 - fraction) + samples[Math.min(left + 1, samples.length - 1)] * fraction;
    const sample = Math.max(-1, Math.min(1, interpolated));
    view.setInt16(44 + index * 2, sample < 0 ? sample * 0x8000 : sample * 0x7fff, true);
  }
  return new Blob([buffer], { type: 'audio/wav' });
}

async function getErrorMessage(response) {
  try {
    const body = await response.json();
    return body.detail || `Request failed (${response.status}).`;
  } catch {
    return `Request failed (${response.status}).`;
  }
}

function LiveCapture({ onEvidence, onTranscript, onSessionChange, onActiveChange, disabled = false }) {
  const [consent, setConsent] = useState(false);
  const [active, setActive] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');
  const [status, setStatus] = useState('Camera stopped');
  const [sessionId, setSessionId] = useState('');
  const [completedSessionId, setCompletedSessionId] = useState('');
  const sessionIdRef = useRef(sessionId);
  const [recordingUrl, setRecordingUrl] = useState('');
  const [stageChunks, setStageChunks] = useState([]);
  const [stageReviewError, setStageReviewError] = useState('');
  const [stageReviewBusy, setStageReviewBusy] = useState('');
  const [stage, setStage] = useState(procedureStages[0]);
  const [stageBusy, setStageBusy] = useState(false);
  const videoRef = useRef(null);
  const canvasRef = useRef(null);
  const streamRef = useRef(null);
  const recorderRef = useRef(null);
  const frameTimerRef = useRef(null);
  const frameBusyRef = useRef(false);
  const uploadChainRef = useRef(Promise.resolve());
  const uploadErrorRef = useRef('');
  const sequenceRef = useRef(0);
  const audioContextRef = useRef(null);
  const audioProcessorRef = useRef(null);
  const audioGainRef = useRef(null);
  const audioBuffersRef = useRef([]);
  const audioSampleCountRef = useRef(0);
  const audioChunkStartRef = useRef(0);
  const audioChunkIndexRef = useRef(0);
  const audioUploadChainRef = useRef(Promise.resolve());
  const audioUploadFailedRef = useRef(false);
  const captureStartedAtRef = useRef(0);
  const mountedRef = useRef(false);
  const stageRef = useRef(stage);
  const onEvidenceRef = useRef(onEvidence);
  const onTranscriptRef = useRef(onTranscript);

  onEvidenceRef.current = onEvidence;
  onTranscriptRef.current = onTranscript;
  stageRef.current = stage;
  sessionIdRef.current = sessionId;

  const loadStageChunks = async (id) => {
    const response = await fetch(`${apiBaseUrl}/api/live-sessions/${id}/segments`);
    if (!response.ok) throw new Error(await getErrorMessage(response));
    const result = await response.json();
    setStageChunks(result.stage_chunks || []);
    setCompletedSessionId(id);
  };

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
      } catch (requestError) {
        if (!disposed) setError(requestError.message || 'Could not receive live agent updates.');
      }
    };
    poll();
    const timer = window.setInterval(poll, 1500);
    return () => {
      disposed = true;
      window.clearInterval(timer);
    };
  }, [sessionId]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      window.clearInterval(frameTimerRef.current);
      onTranscriptRef.current = null;
      const activeSessionId = sessionIdRef.current;
      const recorder = recorderRef.current;
      if (audioProcessorRef.current) {
        audioProcessorRef.current.onaudioprocess = null;
        audioProcessorRef.current.disconnect();
        audioProcessorRef.current = null;
      }
      audioGainRef.current?.disconnect();
      audioGainRef.current = null;
      if (activeSessionId) sendAudioChunk(activeSessionId);
      const audioContext = audioContextRef.current;
      audioContextRef.current = null;
      audioContext?.close();
      const finalizeSession = () => {
        if (!activeSessionId) return;
        Promise.all([uploadChainRef.current, audioUploadChainRef.current])
          .then(async () => {
            const response = await fetch(`${apiBaseUrl}/api/live-sessions/${activeSessionId}/stop`, { method: 'POST' });
            if (!response.ok) throw new Error(await getErrorMessage(response));
          })
          .catch((cleanupError) => console.error('Could not finalize the live capture on unmount.', cleanupError));
      };
      if (recorder?.state === 'recording') {
        recorder.addEventListener('stop', finalizeSession, { once: true });
        recorder.stop();
      } else {
        finalizeSession();
      }
      streamRef.current?.getTracks().forEach((track) => track.stop());
    };
  }, []);

  const setCaptureActive = (value) => {
    setActive(value);
    onActiveChange(value);
  };

  const sendFrame = async (id) => {
    const video = videoRef.current;
    const canvas = canvasRef.current;
    if (!video || !canvas || video.readyState < HTMLMediaElement.HAVE_CURRENT_DATA || frameBusyRef.current) return;
    frameBusyRef.current = true;
    try {
      const width = 640;
      const height = Math.max(1, Math.round(width * video.videoHeight / video.videoWidth));
      canvas.width = width;
      canvas.height = height;
      canvas.getContext('2d').drawImage(video, 0, 0, width, height);
      const frame = await new Promise((resolve) => canvas.toBlob(resolve, 'image/jpeg', 0.68));
      if (!frame) throw new Error('Could not encode the current camera frame.');
      const response = await fetch(
        `${apiBaseUrl}/api/live-sessions/${id}/frames?${new URLSearchParams({
          captured_at: new Date().toISOString(),
          media_time_seconds: ((Date.now() - captureStartedAtRef.current) / 1000).toFixed(3),
          stage: stageRef.current,
        })}`,
        { method: 'POST', headers: { 'Content-Type': 'image/jpeg' }, body: frame },
      );
      if (!response.ok) throw new Error(await getErrorMessage(response));
    } catch (requestError) {
      if (mountedRef.current) setError(requestError.message || 'Frame analysis request failed.');
    } finally {
      frameBusyRef.current = false;
    }
  };

  const sendAudioChunk = (id) => {
    const buffers = audioBuffersRef.current;
    if (!buffers.length || audioUploadFailedRef.current) return Promise.resolve();
    const samples = new Float32Array(audioSampleCountRef.current);
    let offset = 0;
    buffers.forEach((buffer) => {
      samples.set(buffer, offset);
      offset += buffer.length;
    });
    const sampleRate = audioContextRef.current?.sampleRate || 16000;
    const chunkStart = audioChunkStartRef.current;
    const chunkLength = samples.length / sampleRate;
    const chunkStage = stageRef.current;
    audioBuffersRef.current = [];
    audioSampleCountRef.current = 0;
    audioChunkStartRef.current += chunkLength;
    const sequence = audioChunkIndexRef.current++;
    const blob = encodeWav(samples, sampleRate);
    audioUploadChainRef.current = audioUploadChainRef.current.then(async () => {
      const query = new URLSearchParams({
        sequence: String(sequence),
        captured_at: new Date().toISOString(),
        media_time_seconds: chunkStart.toFixed(3),
        stage: chunkStage,
      });
      const response = await fetch(`${apiBaseUrl}/api/live-sessions/${id}/audio?${query}`, {
        method: 'POST',
        headers: { 'Content-Type': 'audio/wav' },
        body: blob,
      });
      if (!response.ok) throw new Error(await getErrorMessage(response));
      const result = await response.json();
      if (result.transcript) onTranscriptRef.current?.(result.transcript);
    }).catch((audioError) => {
      audioUploadFailedRef.current = true;
      if (mountedRef.current) setError(`Local audio transcription failed: ${audioError.message}`);
    });
    return audioUploadChainRef.current;
  };

  const startAudioCapture = async (stream, id) => {
    const audioTracks = stream.getAudioTracks();
    if (!audioTracks.length) throw new Error('Microphone access is required for local speech notes.');
    const audioContext = new AudioContext();
    audioContextRef.current = audioContext;
    await audioContext.resume();
    const source = audioContext.createMediaStreamSource(new MediaStream(audioTracks));
    const processor = audioContext.createScriptProcessor(4096, 1, 1);
    const silentGain = audioContext.createGain();
    silentGain.gain.value = 0;
    processor.onaudioprocess = (event) => {
      const block = new Float32Array(event.inputBuffer.getChannelData(0));
      audioBuffersRef.current.push(block);
      audioSampleCountRef.current += block.length;
      if (audioSampleCountRef.current >= audioContext.sampleRate * audioChunkDurationSeconds) {
        sendAudioChunk(id);
      }
    };
    source.connect(processor);
    processor.connect(silentGain);
    silentGain.connect(audioContext.destination);
    audioProcessorRef.current = processor;
    audioGainRef.current = silentGain;
  };

  const stopAudioCapture = async (id) => {
    if (audioProcessorRef.current) {
      audioProcessorRef.current.onaudioprocess = null;
      audioProcessorRef.current.disconnect();
      audioProcessorRef.current = null;
    }
    audioGainRef.current?.disconnect();
    audioGainRef.current = null;
    sendAudioChunk(id);
    await audioUploadChainRef.current;
    const audioContext = audioContextRef.current;
    audioContextRef.current = null;
    if (audioContext && audioContext.state !== 'closed') await audioContext.close();
  };

  const changeStage = async (nextStage) => {
    if (stageBusy) return;
    const previousStage = stageRef.current;
    if (!active || !sessionId) {
      setStage(nextStage);
      stageRef.current = nextStage;
      return;
    }
    sendAudioChunk(sessionId);
    setStage(nextStage);
    stageRef.current = nextStage;
    setStageBusy(true);
    try {
      const response = await fetch(`${apiBaseUrl}/api/live-sessions/${sessionId}/stage`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          stage: nextStage,
          media_time_seconds: ((Date.now() - captureStartedAtRef.current) / 1000),
        }),
      });
      if (!response.ok) throw new Error(await getErrorMessage(response));
    } catch (stageError) {
      stageRef.current = previousStage;
      setStage(previousStage);
      setError(`Could not mark the procedure stage: ${stageError.message}`);
    } finally {
      setStageBusy(false);
    }
  };

  const startCapture = async () => {
    if (!consent) {
      setError('Confirm authorization and frame-sharing notice before starting capture.');
      return;
    }
    setBusy(true);
    setError('');
    setStageReviewError('');
    setStageChunks([]);
    setCompletedSessionId('');
    setRecordingUrl('');
    uploadErrorRef.current = '';
    uploadChainRef.current = Promise.resolve();
    audioUploadChainRef.current = Promise.resolve();
    audioUploadFailedRef.current = false;
    sequenceRef.current = 0;
    audioChunkIndexRef.current = 0;
    audioChunkStartRef.current = 0;
    audioSampleCountRef.current = 0;
    audioBuffersRef.current = [];
    setStatus('Connecting to local agent…');
    let stream;
    let createdSession;
    try {
      if (!navigator.mediaDevices?.getUserMedia || !window.MediaRecorder) {
        throw new Error('This browser does not support camera capture. Use a current browser over localhost or HTTPS.');
      }
      setStatus('Checking local model connection…');
      let healthResponse;
      try {
        healthResponse = await fetch(`${apiBaseUrl}/api/health/agent`);
      } catch {
        throw new Error(
          `Cannot reach the local agent at ${apiBaseUrl}. Start the backend and local model first; camera permission is requested after this check succeeds.`,
        );
      }
      if (!healthResponse.ok) throw new Error(await getErrorMessage(healthResponse));
      const health = await healthResponse.json();
      const speechResponse = await fetch(`${apiBaseUrl}/api/health/speech`);
      if (!speechResponse.ok) throw new Error(await getErrorMessage(speechResponse));
      const speechHealth = await speechResponse.json();
      if (!speechHealth.ready) throw new Error(speechHealth.detail || 'Local speech recognition is not ready.');
      stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: 'environment', width: { ideal: 1280 }, height: { ideal: 720 } },
        audio: { echoCancellation: true, noiseSuppression: true },
      });
      const mimeType = ['video/webm;codecs=vp8,opus', 'video/webm', 'video/mp4']
        .find((candidate) => MediaRecorder.isTypeSupported(candidate));
      if (!mimeType) throw new Error('This browser does not support WebM or MP4 video recording.');
      const sessionResponse = await fetch(`${apiBaseUrl}/api/live-sessions`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mime_type: mimeType }),
      });
      if (!sessionResponse.ok) throw new Error(await getErrorMessage(sessionResponse));
      createdSession = await sessionResponse.json();
      streamRef.current = stream;
      setSessionId(createdSession.session_id);
      onSessionChange(createdSession.session_id);
      captureStartedAtRef.current = Date.now();
      await startAudioCapture(stream, createdSession.session_id);
      if (videoRef.current) {
        videoRef.current.srcObject = stream;
        await videoRef.current.play();
      }

      const recorder = new MediaRecorder(stream, { mimeType });
      recorderRef.current = recorder;
      recorder.ondataavailable = (event) => {
        if (!event.data.size) return;
        const sequence = sequenceRef.current++;
        const query = new URLSearchParams({
          sequence: String(sequence),
          stage: stageRef.current,
          media_time_seconds: ((Date.now() - captureStartedAtRef.current) / 1000).toFixed(3),
        });
        uploadChainRef.current = uploadChainRef.current.then(async () => {
          const response = await fetch(
            `${apiBaseUrl}/api/live-sessions/${createdSession.session_id}/chunks?${query}`,
            { method: 'POST', headers: { 'Content-Type': 'application/octet-stream' }, body: event.data },
          );
          if (!response.ok) throw new Error(await getErrorMessage(response));
        }).then(() => {
          setStatus('Recording locally · local model observing');
        }).catch((uploadError) => {
          uploadErrorRef.current = uploadError.message;
          setError(`Recording upload failed: ${uploadError.message}`);
          setStatus('Recording storage error');
        });
      };
      recorder.start(2000);
      frameTimerRef.current = window.setInterval(() => sendFrame(createdSession.session_id), 2000);
      setCaptureActive(true);
      setStatus(`Recording locally · ${health.vision_model} observing`);
    } catch (captureError) {
      if (createdSession) {
        try {
          await stopAudioCapture(createdSession.session_id);
        } catch (audioStopError) {
          console.error('Could not finalize the failed audio capture.', audioStopError);
        }
      }
      audioContextRef.current?.close();
      audioContextRef.current = null;
      stream?.getTracks().forEach((track) => track.stop());
      streamRef.current = null;
      if (createdSession) {
        try {
          await fetch(`${apiBaseUrl}/api/live-sessions/${createdSession.session_id}/stop`, { method: 'POST' });
        } catch (stopError) {
          console.error('Could not close the failed live session.', stopError);
        }
        setSessionId('');
      }
      setError(captureError.message || 'Could not start live capture.');
      setStatus('Camera stopped');
    } finally {
      setBusy(false);
    }
  };

  const stopCapture = async () => {
    if (!sessionId) return;
    const finishedSessionId = sessionId;
    setBusy(true);
    setError('');
    setStatus('Finishing recording upload…');
    window.clearInterval(frameTimerRef.current);
    const recorder = recorderRef.current;
    if (recorder?.state === 'recording') {
      await new Promise((resolve) => {
        recorder.addEventListener('stop', resolve, { once: true });
        recorder.stop();
      });
    }
    await stopAudioCapture(sessionId);
    streamRef.current?.getTracks().forEach((track) => track.stop());
    streamRef.current = null;
    await uploadChainRef.current;
    try {
      const response = await fetch(`${apiBaseUrl}/api/live-sessions/${sessionId}/stop`, { method: 'POST' });
      if (!response.ok) throw new Error(await getErrorMessage(response));
      const result = await response.json();
      if (result.recording_url) setRecordingUrl(`${apiBaseUrl}${result.recording_url}`);
      setCompletedSessionId(finishedSessionId);
      try {
        await loadStageChunks(finishedSessionId);
      } catch (segmentsError) {
        setStageReviewError(`Video saved, but stage chunks could not be loaded: ${segmentsError.message}`);
      }
      setStatus(uploadErrorRef.current
        ? 'Recording may be incomplete'
        : result.recording_saved
          ? `Recording saved · ${result.segment_count} stage-indexed chunks`
          : 'No recording chunks were saved');
      if (uploadErrorRef.current) {
        setError(`Recording may be incomplete: ${uploadErrorRef.current}`);
      }
    } catch (stopError) {
      setError(stopError.message || 'Could not finalize the recording.');
      setStatus('Stop failed');
    } finally {
      setCaptureActive(false);
      setBusy(false);
      setSessionId('');
    }
  };

  const reviewStageSuggestion = async (suggestion, status) => {
    if (!completedSessionId) return;
    setStageReviewBusy(suggestion.event_id);
    setStageReviewError('');
    try {
      const response = await fetch(
        `${apiBaseUrl}/api/live-sessions/${completedSessionId}/events/${suggestion.event_id}/stage-review`,
        {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            status,
            stage: status === 'confirmed' ? suggestion.suggested_stage : null,
          }),
        },
      );
      if (!response.ok) throw new Error(await getErrorMessage(response));
      setStageChunks((current) => current.map((chunk) => ({
        ...chunk,
        suggestions: chunk.suggestions.map((item) => item.event_id === suggestion.event_id
          ? {
            ...item,
            review_status: status,
            confirmed_stage: status === 'confirmed' ? suggestion.suggested_stage : null,
          }
          : item),
      })));
    } catch (reviewError) {
      setStageReviewError(`Could not save stage review: ${reviewError.message}`);
    } finally {
      setStageReviewBusy('');
    }
  };

  return (
    <div className="live-capture">
      <div className={`live-video-wrap ${active ? '' : 'is-hidden'}`}>
        <video ref={videoRef} className="media-player live-video" autoPlay muted playsInline />
        <span className="live-indicator"><i /> LIVE</span>
        <span className="live-video-label">Live video + microphone · local analysis active</span>
      </div>
      {!active && (
        <div className="live-camera-placeholder">
          <Camera size={22} />
          {recordingUrl ? (
            <>
              <strong>Saved operation recording</strong>
              <video className="media-player recorded-operation-video" src={recordingUrl} controls playsInline />
              <a href={recordingUrl} download>Download saved recording</a>
            </>
          ) : (
            <>
              <strong>Live camera is stopped</strong>
              <span>Start capture to display, record, and analyze the camera feed together.</span>
            </>
          )}
        </div>
      )}
      <label className="capture-consent">
        <input type="checkbox" checked={consent} disabled={active || busy} onChange={(event) => setConsent(event.target.checked)} />
        <span>Synthetic/de-identified footage only. Media is stored on the configured local backend; do not capture real patient information in this prototype.</span>
      </label>
      <div className="capture-stage">
        <label htmlFor="capture-stage"><span>Current procedure stage</span>
          <select id="capture-stage" value={stage} disabled={busy || stageBusy} onChange={(event) => changeStage(event.target.value)}>
            {procedureStages.map((item) => <option key={item}>{item}</option>)}
          </select>
        </label>
        <span><Mic size={13} /> Audio is transcribed locally in short chunks; all transcripts require clinician review.</span>
      </div>
      <div className="capture-toolbar">
        <button className={active ? 'stop-capture-button' : 'start-capture-button'} disabled={busy || (!active && (!consent || disabled))} onClick={active ? stopCapture : startCapture}>
          {busy ? <LoaderCircle size={15} className="capture-spinner" /> : active ? <CircleStop size={15} /> : <Camera size={15} />}
          {busy ? 'Please wait…' : active ? 'Stop & save' : 'Start live capture'}
        </button>
        <span className={active ? 'capture-status is-live' : 'capture-status'}>{disabled && !active ? 'Stop the other capture before using the webcam.' : status}</span>
      </div>
      {error && <p className="capture-error" role="alert"><ShieldAlert size={14} />{error}</p>}
      {stageReviewError && <p className="capture-error" role="alert">{stageReviewError}</p>}
      {stageChunks.length > 0 && (
        <section className="postop-video-chunks">
          <div className="workflow-panel-heading"><h3>Post-operation video chunks</h3><span>{stageChunks.length} stage clips · confirm AI cues</span></div>
          <p>Stage markers create the clip boundaries. Local-model observations may suggest a stage; confirm or reject each suggestion before using it in documentation.</p>
          {stageChunks.map((chunk) => (
            <article className="postop-video-chunk" key={`${completedSessionId}-${chunk.index}`}>
              <div><strong>{chunk.stage}</strong><span>{formatOffset(chunk.start_seconds)}–{formatOffset(chunk.end_seconds)} · {chunk.media_parts.length} saved video parts · {chunk.marker_source}</span></div>
              <a href={`${recordingUrl}#t=${chunk.start_seconds},${Math.max(chunk.start_seconds + 1, chunk.end_seconds)}`} target="_blank" rel="noreferrer">Play clip</a>
              {chunk.suggestions.map((suggestion) => (
                <div className="stage-suggestion" key={suggestion.event_id}>
                  <span><strong>AI cue · {suggestion.suggested_stage}</strong><small>{suggestion.detail} · {formatOffset(suggestion.media_time_seconds)} · {suggestion.review_status === 'pending' ? 'Not confirmed' : suggestion.review_status}</small></span>
                  {suggestion.review_status === 'pending' ? (
                    <div>
                      <button type="button" disabled={Boolean(stageReviewBusy)} onClick={() => reviewStageSuggestion(suggestion, 'confirmed')}>{stageReviewBusy === suggestion.event_id ? 'Saving…' : 'Confirm'}</button>
                      <button type="button" disabled={Boolean(stageReviewBusy)} onClick={() => reviewStageSuggestion(suggestion, 'rejected')}>Reject</button>
                    </div>
                  ) : suggestion.review_status === 'confirmed' ? (
                    <strong>Confirmed as {suggestion.confirmed_stage}</strong>
                  ) : <strong>Rejected</strong>}
                </div>
              ))}
            </article>
          ))}
        </section>
      )}
      <canvas ref={canvasRef} className="capture-canvas" aria-hidden="true" />
    </div>
  );
}

export default LiveCapture;