import React, { useEffect, useRef, useState } from 'react';
import SyntheticEvidenceReplay from './SyntheticEvidenceReplay';
import LiveCapture from './LiveCapture';
import LiveVideoDemo from './LiveVideoDemo';
import { CaseCloseout, CaseSummary, FollowUpTracker, OperativeNote, PreOpContext, ReviewQueue } from './WorkflowStages';
import { useCaseSocket } from './useCaseSocket';
import {
  Activity, AlertTriangle, ArrowLeft, Bell, CalendarDays, Check,
  ChevronDown, ChevronRight, CircleHelp, ClipboardList, Clock3,
  Eye, FileText, LayoutDashboard, Menu, MessageSquareText, Mic, MoreHorizontal,
  PackageCheck, PanelLeftClose, Play, Search, Settings, Stethoscope,
  Users, X,
} from 'lucide-react';

const initialCaseContext = {
  case_id: 'ORB-DEMO-003',
  synthetic_only: true,
  patient: { name: 'Demo Patient', id: 'UHID MH-24-018642', age: 58, sex: 'Male' },
  procedure: { name: 'Total Knee Replacement', side: 'right', date: '2025-02-12', location: 'OT-3' },
  allergies: [{ substance: 'latex', reaction: 'contact urticaria', status: 'active', source: 'hims' }],
  prior_surgeries: [{ procedure: 'left knee arthroplasty', date: '2023-08-18', source: 'hims' }],
  planned_implants: [
    { component: 'femoral component', size: 4, side: 'right' },
    { component: 'tibial baseplate', size: 3 },
  ],
  labs: [{ name: 'haemoglobin', value: 12.8, unit: 'g/dL' }],
  team: { surgeon: 'Dr. Arjun Mehta', anaesthetist: 'Dr. N. Iyer', circulating_nurse: 'Sr. Nurse R. Shah' },
  last_synced: {
    patient: '2025-02-12T08:58:14Z',
    allergies: '2025-02-12T08:58:14Z',
    prior_surgeries: '2025-02-12T08:58:14Z',
    planned_implants: '2025-02-12T08:58:14Z',
    labs: '2025-02-12T09:01:22Z',
    team: '2025-02-12T08:58:14Z',
  },
};
const liveApiBaseUrl = import.meta.env.VITE_API_BASE_URL || 'http://127.0.0.1:8000';
const caseId = 'ORB-DEMO-003';
const patientContextFields = [
  'case_id', 'synthetic_only', 'patient', 'procedure', 'allergies',
  'prior_surgeries', 'planned_implants', 'labs', 'team', 'last_synced',
];

async function requestCaseApi(path, options = {}) {
  const response = await fetch(`${liveApiBaseUrl}${path}`, {
    ...options,
    headers: {
      ...(options.body ? { 'Content-Type': 'application/json' } : {}),
      ...options.headers,
    },
  });
  let result;
  try {
    result = await response.json();
  } catch {
    result = {};
  }
  if (!response.ok) {
    const detail = result.detail;
    const message = typeof detail === 'string'
      ? detail
      : detail?.message || `Request failed (${response.status}).`;
    throw new Error(message);
  }
  return result;
}

function mapCaseEvent(event) {
  const category = event.type.includes('implant')
    ? 'implant'
    : event.type.includes('blood') || event.type.includes('milestone')
      ? 'milestone'
      : 'procedure';
  const status = {
    ai_observed: 'observed',
    review_required: 'pending',
    confirmed: 'verified',
    rejected: 'rejected',
    suppressed: 'suppressed',
  }[event.status] || 'pending';
  const timestamp = new Date(event.timestamp);
  return {
    id: event.id,
    caseId: event.case_id,
    caseEvent: true,
    apiType: event.type,
    timestamp: event.timestamp,
    time: Number.isNaN(timestamp.getTime())
      ? event.timestamp
      : timestamp.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false }),
    title: event.type.split('_').map((word) => word.charAt(0).toUpperCase() + word.slice(1)).join(' '),
    detail: event.description,
    type: category,
    status,
    source: (event.sources || [event.source]).join(' + '),
    confidence: Math.round(event.confidence * 100),
    needsReview: event.status === 'review_required',
    evidenceRef: event.evidence_ref,
    payload: event.payload,
    previousVersionId: event.previous_version_id,
  };
}

function extractPatientContext(caseData) {
  return Object.fromEntries(
    patientContextFields.map((field) => [field, caseData[field]]),
  );
}

function dashboardPatient(context) {
  return {
    ...context.patient,
    procedure: `${context.procedure.side ? `${context.procedure.side.toUpperCase()} ` : ''}${context.procedure.name}`,
    procedureDate: context.procedure.date,
    location: context.procedure.location,
    caseId: context.case_id,
    surgeon: context.team.surgeon,
    anesthetist: context.team.anaesthetist,
    nurse: context.team.circulating_nurse,
  };
}

function dateAfterDays(dateString, days) {
  const date = new Date(`${dateString}T00:00:00`);
  if (Number.isNaN(date.getTime()) || !Number.isInteger(Number(days)) || Number(days) < 1) return '';
  date.setDate(date.getDate() + Number(days));
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
}

function localDateString(date) {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, '0')}-${String(date.getDate()).padStart(2, '0')}`;
}

function formatVideoOffset(seconds) {
  const total = Math.max(0, Math.floor(seconds));
  const hours = Math.floor(total / 3600);
  const minutes = Math.floor((total % 3600) / 60);
  const remainder = total % 60;
  return [hours, minutes, remainder].map((value) => String(value).padStart(2, '0')).join(':');
}

function formatDate(dateString) {
  if (!dateString) return 'Not scheduled';
  return new Date(`${dateString}T00:00:00`).toLocaleDateString();
}

function formatReportType(type) {
  return ({ blood: 'Blood report', xray: 'X-ray', mri: 'MRI', other: 'Other report' })[type] || 'Report';
}

function getInitials(name) {
  return String(name || '').trim().split(/\s+/).slice(0, 2).map((part) => part[0] || '').join('').toUpperCase() || 'P';
}

function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, (character) => ({
    '&': '&amp;',
    '<': '&lt;',
    '>': '&gt;',
    '"': '&quot;',
    "'": '&#39;',
  }[character]));
}

const requiredMedicationOrderFields = ['medication', 'strength', 'dose', 'route', 'frequency', 'duration'];
const medicationOrderFields = [...requiredMedicationOrderFields, 'quantity'];

function hasMedicationOrderValues(order) {
  return medicationOrderFields.some((field) => String(order[field]).trim());
}

function hasIncompleteMedicationOrder(order) {
  return requiredMedicationOrderFields.some((field) => !String(order[field]).trim());
}

function downloadLocalFile(blob, filename) {
  const url = URL.createObjectURL(blob);
  const link = document.createElement('a');
  link.href = url;
  link.download = filename;
  link.style.display = 'none';
  document.body.appendChild(link);
  link.click();
  window.setTimeout(() => {
    link.remove();
    URL.revokeObjectURL(url);
  }, 1000);
}

const procedureSteps = [
  { name: 'Preparation', eventTypes: ['anaesthesia_started', 'tourniquet_inflated'] },
  { name: 'Approach', eventTypes: ['incision'] },
  { name: 'Bone preparation', eventTypes: ['bone_preparation_complete'] },
  { name: 'Implantation', eventTypes: ['implant_scanned', 'implant_implanted'] },
  { name: 'Closure', eventTypes: ['closure_documented'] },
];

function buildDraftNote(events, patient) {
  const verifiedEvents = events.filter((event) => event.status === 'verified')
    .sort((a, b) => a.time.localeCompare(b.time));
  const eventLines = verifiedEvents.length
    ? verifiedEvents.map((event) => `${event.time} — ${event.stage ? `[${event.stage}] ` : ''}${event.title}: ${event.detail}`).join('\n')
    : 'Not documented in the available confirmed events.';
  const bloodLossEvent = verifiedEvents.find((event) => event.type === 'milestone' && event.title.toLowerCase().includes('blood loss'));
  const implantEvents = verifiedEvents.filter((event) => event.type === 'implant');
  return (
    `DRAFT OPERATIVE NOTE — REQUIRES CLINICIAN REVIEW\n\n` +
    `Patient: ${patient.name} · ${patient.id}\n` +
    `Procedure: ${patient.procedure}\n` +
    `Pre-operative diagnosis: Not documented in the available patient context.\n\n` +
    `Confirmed timeline events:\n${eventLines}\n\n` +
    `Implants: ${implantEvents.length ? implantEvents.map((event) => event.detail).join('; ') : 'Not documented.'}\n` +
    `Estimated blood loss: ${bloodLossEvent?.detail || 'Not documented.'}\n` +
    `Specimen disposition: Not documented.\n\n` +
    `This prototype draft uses synthetic demonstration data. Verify all details and complete the clinical record through the approved hospital workflow.`
  );
}

function App() {
  const [events, setEvents] = useState([]);
  const [caseContext, setCaseContext] = useState(initialCaseContext);
  const [intakeInfo, setIntakeInfo] = useState(null);
  const [caseReports, setCaseReports] = useState([]);
  const [reportsLoading, setReportsLoading] = useState(false);
  const [workflowStep, setWorkflowStep] = useState(0);
  const [identityVerified, setIdentityVerified] = useState(false);
  const [activeTab, setActiveTab] = useState('Timeline');
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [filter, setFilter] = useState('All');
  const [sessionRunning, setSessionRunning] = useState(false);
  const [sessionEnded, setSessionEnded] = useState(false);
  const [elapsed, setElapsed] = useState(0);
  const [caseStatus, setCaseStatus] = useState('loading');
  const [caseStartedAt, setCaseStartedAt] = useState('');
  const [caseEndedAt, setCaseEndedAt] = useState('');
  const [simulationActive, setSimulationActive] = useState(false);
  const [apiError, setApiError] = useState('');
  const [failureAlert, setFailureAlert] = useState('');
  const [draftText, setDraftText] = useState('');
  const [draftSaved, setDraftSaved] = useState(false);
  const [noteId, setNoteId] = useState('');
  const [noteReviewed, setNoteReviewed] = useState(false);
  const [reviewEditing, setReviewEditing] = useState(false);
  const [reviewDetail, setReviewDetail] = useState('');
  const [signerName, setSignerName] = useState(initialCaseContext.team.surgeon);
  const [signatureConfirmed, setSignatureConfirmed] = useState(false);
  const [receiverName, setReceiverName] = useState('');
  const [handoverConfirmed, setHandoverConfirmed] = useState(false);
  const [exportDownloaded, setExportDownloaded] = useState(false);
  const [clinicalDocumentDownloaded, setClinicalDocumentDownloaded] = useState(false);
  const [caseClosedAt, setCaseClosedAt] = useState('');
  const [followUpDays, setFollowUpDays] = useState('');
  const [followUpPlanDate, setFollowUpPlanDate] = useState('');
  const [postoperativeInstructions, setPostoperativeInstructions] = useState('');
  const [medicationOrders, setMedicationOrders] = useState([]);
  const [addendumText, setAddendumText] = useState('');
  const [addenda, setAddenda] = useState([]);
  const [activeWorkspace, setActiveWorkspace] = useState('case');
  const [selectedFollowUpId, setSelectedFollowUpId] = useState('');
  const [followUpVisits, setFollowUpVisits] = useState([]);
  const [chatMessages, setChatMessages] = useState([
    { role: 'assistant', text: 'VEGA is ready. Ask about the patient, procedure, or recorded events, or say “Vega, …” during live capture.' },
  ]);
  const [chatInput, setChatInput] = useState('');
  const [voiceRepliesEnabled, setVoiceRepliesEnabled] = useState(false);
  const [localVoiceAvailable, setLocalVoiceAvailable] = useState(false);
  const [notifyOpen, setNotifyOpen] = useState(false);
  const [reviewEvent, setReviewEvent] = useState(null);
  const [liveSessionId, setLiveSessionId] = useState(() => window.localStorage.getItem('neurova:last-live-session') || '');
  const [liveCaptureActive, setLiveCaptureActive] = useState(false);
  const [liveReviewError, setLiveReviewError] = useState('');
  const chatEndRef = useRef(null);
  const patient = dashboardPatient(caseContext);
  const procedureDate = caseContext.procedure.date;

  const handleCaseSocketMessage = (message) => {
    if (message.event === 'snapshot') {
      setEvents((current) => {
        const liveEvidence = current.filter((event) => !event.caseEvent);
        return [...message.data.map(mapCaseEvent), ...liveEvidence];
      });
    } else if (message.event === 'timeline_event') {
      const incoming = mapCaseEvent(message.data);
      setEvents((current) => [
        ...current.filter((event) => event.id !== incoming.id),
        incoming,
      ]);
    } else if (message.event === 'simulation_complete') {
      setSimulationActive(false);
    } else if (message.event === 'simulation_failed') {
      setSimulationActive(false);
      setApiError(message.message || 'The scripted event feed stopped unexpectedly.');
    } else if (message.event === 'failure') {
      setFailureAlert(message.data.message);
    } else if (message.event === 'case_reset') {
      setEvents([]);
      setCaseContext(initialCaseContext);
      setIntakeInfo(null);
      setCaseReports([]);
      setWorkflowStep(0);
      setIdentityVerified(false);
      setCaseStatus('preop');
      setSessionRunning(false);
      setSessionEnded(false);
      setCaseStartedAt('');
      setCaseEndedAt('');
      setElapsed(0);
      setSimulationActive(false);
      setFailureAlert('');
      setDraftText('');
      setNoteId('');
      setNoteReviewed(false);
    }
  };
  const connectionStatus = useCaseSocket(
    liveApiBaseUrl,
    caseId,
    caseStatus === 'in_progress' || caseStatus === 'review',
    handleCaseSocketMessage,
  );

  useEffect(() => {
    if (!caseStartedAt) return undefined;
    const updateElapsed = () => {
      const start = new Date(caseStartedAt).getTime();
      const end = sessionEnded && caseEndedAt ? new Date(caseEndedAt).getTime() : Date.now();
      if (Number.isFinite(start) && Number.isFinite(end)) {
        setElapsed(Math.max(0, Math.floor((end - start) / 1000)));
      }
    };
    updateElapsed();
    const timer = setInterval(updateElapsed, 1000);
    return () => clearInterval(timer);
  }, [caseStartedAt, caseEndedAt, sessionEnded]);

  useEffect(() => {
    let disposed = false;
    setReportsLoading(true);
    const restoreCase = async () => {
      try {
        const [caseData, eventData, reportData] = await Promise.all([
          requestCaseApi(`/cases/${caseId}`),
          requestCaseApi(`/cases/${caseId}/events`),
          requestCaseApi(`/cases/${caseId}/reports`),
        ]);
        if (disposed) return;
        setCaseContext(extractPatientContext(caseData));
        setIntakeInfo(caseData.intake);
        setCaseReports(reportData.reports);
        setReportsLoading(false);
        setEvents(eventData.events.map(mapCaseEvent));
        setIdentityVerified(caseData.identity_verified);
        setCaseStartedAt(caseData.started_at || '');
        setCaseEndedAt(caseData.ended_at || '');
        setCaseStatus(caseData.status);
        setFailureAlert(caseData.failures.map((failure) => failure.message).join(' · '));
        if (caseData.status === 'in_progress') {
          setWorkflowStep(1);
          setSessionRunning(true);
          setSessionEnded(false);
        } else if (caseData.status === 'review') {
          setWorkflowStep(2);
          setSessionRunning(false);
          setSessionEnded(true);
        }
      } catch (error) {
        if (!disposed) {
          setApiError(`Could not load the synthetic case: ${error.message}`);
          setReportsLoading(false);
        }
      }
    };
    restoreCase();
    return () => { disposed = true; };
  }, []);

  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [chatMessages]);

  useEffect(() => {
    const updateLocalVoices = () => {
      setLocalVoiceAvailable(Boolean(
        window.speechSynthesis?.getVoices().some((voice) => voice.localService),
      ));
    };
    updateLocalVoices();
    window.speechSynthesis?.addEventListener('voiceschanged', updateLocalVoices);
    return () => {
      window.speechSynthesis?.removeEventListener('voiceschanged', updateLocalVoices);
      window.speechSynthesis?.cancel();
    };
  }, []);

  useEffect(() => {
    if (!liveSessionId) return undefined;
    let disposed = false;
    fetch(`${liveApiBaseUrl}/api/live-sessions/${liveSessionId}/events?after=0`)
      .then(async (response) => {
        if (!response.ok) {
          const result = await response.json();
          throw new Error(result.detail || `Could not restore saved evidence (${response.status}).`);
        }
        return response.json();
      })
      .then((result) => {
        if (disposed) return;
        setEvents((current) => {
          const existingIds = new Set(current.map((item) => item.id));
          return [...current, ...result.events.filter((item) => !existingIds.has(item.id))];
        });
      })
      .catch((error) => {
        if (!disposed) {
          setChatMessages((current) => [...current, {
            role: 'assistant',
            text: `Could not restore the last saved video evidence: ${error.message}`,
          }]);
        }
      });
    return () => { disposed = true; };
  }, []);

  const savePatientContext = async (context, enteredByRole) => {
    const result = await requestCaseApi(`/cases/${caseId}/context`, {
      method: 'PUT',
      body: JSON.stringify({ context, entered_by_role: enteredByRole }),
    });
    setCaseContext(result.context);
    setIntakeInfo(result.intake);
    setSignerName(result.context.team.surgeon);
  };

  const uploadPatientReport = async ({ file, type, title, summary, recordedOn }) => {
    const extension = file.name.split('.').pop()?.toLowerCase();
    const mediaType = file.type || ({
      pdf: 'application/pdf',
      jpg: 'image/jpeg',
      jpeg: 'image/jpeg',
      png: 'image/png',
    })[extension];
    if (!mediaType) throw new Error('Choose a PDF, JPEG, or PNG report.');
    if (file.size > 20 * 1024 * 1024) throw new Error('Report exceeds the 20 MB prototype limit.');
    const query = new URLSearchParams({ report_type: type, title, summary });
    if (recordedOn) query.set('recorded_on', recordedOn);
    const response = await fetch(`${liveApiBaseUrl}/cases/${caseId}/reports?${query}`, {
      method: 'POST',
      headers: {
        'Content-Type': mediaType,
        'X-Filename': encodeURIComponent(file.name),
      },
      body: file,
    });
    let result;
    try {
      result = await response.json();
    } catch {
      result = {};
    }
    if (!response.ok) {
      const detail = result.detail;
      throw new Error(typeof detail === 'string' ? detail : `Report upload failed (${response.status}).`);
    }
    setCaseReports((current) => [result, ...current]);
  };

  const timeString = `${String(Math.floor(elapsed / 60)).padStart(2, '0')}:${String(elapsed % 60).padStart(2, '0')}`;
  const plannedFollowUpDate = followUpDays
    ? (followUpPlanDate || dateAfterDays(localDateString(new Date()), followUpDays))
    : '';
  const filteredEvents = (filter === 'All' ? events : events.filter((event) => event.type === filter.toLowerCase()))
    .slice()
    .sort((a, b) => b.time.localeCompare(a.time));
  const caseProcedureSteps = procedureSteps.map((step, index) => {
    const confirmedEvent = events.find((event) => (
      event.caseEvent && event.status === 'verified' && step.eventTypes.includes(event.apiType)
    ));
    const priorPhaseIncomplete = procedureSteps
      .slice(0, index)
      .some((prior) => !events.some((event) => (
        event.caseEvent && event.status === 'verified' && prior.eventTypes.includes(event.apiType)
      )));
    return {
      name: step.name,
      time: confirmedEvent?.time || '—',
      state: confirmedEvent ? 'done' : caseStatus === 'in_progress' && !priorPhaseIncomplete ? 'active' : 'next',
    };
  });
  const confirmedBloodLoss = events.find((event) => event.apiType === 'estimated_blood_loss' && event.status === 'verified');
  const confirmedImplantCount = events.filter((event) => event.type === 'implant' && event.status === 'verified').length;

  const startCase = async () => {
    if (!identityVerified) return;
    setApiError('');
    try {
      const result = await requestCaseApi(`/cases/${caseId}/start`, {
        method: 'POST',
        body: JSON.stringify({ identity_verified: true }),
      });
      setCaseStatus(result.status);
      setCaseStartedAt(result.started_at);
      setCaseEndedAt('');
      setElapsed(0);
      setSessionRunning(true);
      setSessionEnded(false);
      setWorkflowStep(1);
    } catch (error) {
      setApiError(`Could not start the case: ${error.message}`);
    }
  };

  const endSession = async () => {
    if (liveCaptureActive) {
      setChatMessages((current) => [...current, {
        role: 'assistant',
        text: 'Stop and save the live camera capture before ending the case session.',
      }]);
      return;
    }
    setApiError('');
    try {
      const result = await requestCaseApi(`/cases/${caseId}/end`, { method: 'POST' });
      setCaseStatus(result.status);
      setCaseEndedAt(result.ended_at);
      setSessionRunning(false);
      setSessionEnded(true);
      setWorkflowStep(2);
    } catch (error) {
      setApiError(`Could not end the case: ${error.message}`);
    }
  };

  const simulateEvents = async () => {
    setApiError('');
    try {
      await requestCaseApi(`/cases/${caseId}/simulate`, { method: 'POST' });
      setSimulationActive(true);
    } catch (error) {
      setApiError(`Could not start the scripted feed: ${error.message}`);
    }
  };

  const resetDemoCase = async () => {
    setApiError('');
    try {
      await requestCaseApi(`/cases/${caseId}/reset`, { method: 'POST' });
      setEvents([]);
      setCaseContext(initialCaseContext);
      setIntakeInfo(null);
      setCaseReports([]);
      setWorkflowStep(0);
      setIdentityVerified(false);
      setCaseStatus('preop');
      setCaseStartedAt('');
      setCaseEndedAt('');
      setSessionRunning(false);
      setSessionEnded(false);
      setElapsed(0);
      setSimulationActive(false);
      setFailureAlert('');
      setDraftText('');
      setNoteId('');
      setNoteReviewed(false);
    } catch (error) {
      setApiError(`Could not reset the demo case: ${error.message}`);
    }
  };

  const injectFailure = async (event) => {
    const failureType = event.target.value;
    event.target.value = '';
    if (!failureType) return;
    setApiError('');
    try {
      const result = await requestCaseApi(`/cases/${caseId}/fail/${failureType}`, { method: 'POST' });
      setFailureAlert(result.message);
    } catch (error) {
      setApiError(`Could not inject the demo failure: ${error.message}`);
    }
  };

  const verifyEvent = async (id) => {
    const target = events.find((event) => event.id === id);
    if (!target) return false;
    const detail = reviewEvent?.id === id && reviewEditing ? reviewDetail : target.detail;
    setLiveReviewError('');
    if (target.caseEvent) {
      try {
        const result = await requestCaseApi(`/events/${encodeURIComponent(id)}/review`, {
          method: 'PATCH',
          body: JSON.stringify({
            action: reviewEditing ? 'edit' : 'accept',
            ...(reviewEditing ? { description: detail } : {}),
            reviewer: patient.surgeon,
          }),
        });
        const updatedEvent = mapCaseEvent(result.event);
        const updatedEvents = [...events.filter((event) => event.id !== id), updatedEvent];
        setEvents(updatedEvents);
        if (workflowStep >= 3) setDraftText(buildDraftNote(updatedEvents, patient));
        setDraftSaved(false);
        return true;
      } catch (error) {
        setLiveReviewError(error.message || 'Could not save this review decision.');
        return false;
      }
    }
    if (target.evidenceUrl && (target.sessionId || liveSessionId)) {
      try {
        const response = await fetch(`${liveApiBaseUrl}/api/live-sessions/${target.sessionId || liveSessionId}/events/${id}`, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ status: 'verified', detail }),
        });
        if (!response.ok) {
          const result = await response.json();
          throw new Error(result.detail || `Review update failed (${response.status}).`);
        }
      } catch (error) {
        setLiveReviewError(error.message || 'Could not save this review decision.');
        return false;
      }
    }
    const updatedEvents = events.map((event) => event.id === id
      ? { ...event, status: 'verified', detail }
      : event);
    setEvents(updatedEvents);
    if (workflowStep >= 3) setDraftText(buildDraftNote(updatedEvents, patient));
    setDraftSaved(false);
    return true;
  };

  const rejectEvent = async (id) => {
    const target = events.find((event) => event.id === id);
    if (target?.caseEvent) {
      setLiveReviewError('');
      try {
        const result = await requestCaseApi(`/events/${encodeURIComponent(id)}/review`, {
          method: 'PATCH',
          body: JSON.stringify({ action: 'reject', reviewer: patient.surgeon }),
        });
        const rejectedEvent = mapCaseEvent(result.event);
        setEvents((current) => current.map((event) => event.id === id ? rejectedEvent : event));
        return true;
      } catch (error) {
        setLiveReviewError(error.message || 'Could not save this review decision.');
        return false;
      }
    }
    if (target?.evidenceUrl && (target.sessionId || liveSessionId)) {
      setLiveReviewError('');
      try {
        const response = await fetch(`${liveApiBaseUrl}/api/live-sessions/${target.sessionId || liveSessionId}/events/${id}`, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ status: 'rejected' }),
        });
        if (!response.ok) {
          const result = await response.json();
          throw new Error(result.detail || `Review update failed (${response.status}).`);
        }
      } catch (error) {
        setLiveReviewError(error.message || 'Could not save this review decision.');
        return false;
      }
    }
    setEvents((current) => current.map((event) => event.id === id ? { ...event, status: 'rejected' } : event));
    return true;
  };

  const receiveLiveEvidence = (event) => {
    setEvents((current) => current.some((item) => item.id === event.id) ? current : [event, ...current]);
    const timeLabel = event.mediaTimeSeconds == null
      ? new Date(event.time).toLocaleTimeString()
      : formatVideoOffset(event.mediaTimeSeconds);
    const isTranscript = event.source?.includes('room audio');
    setChatMessages((current) => current.some((item) => item.evidenceId === event.id)
      ? current
      : [...current, {
        role: 'assistant',
        evidenceId: event.id,
        text: isTranscript
          ? `Speech transcript at ${timeLabel} · ${event.stage || 'Unassigned stage'}: ${event.detail}`
          : `Frame at ${timeLabel} flagged for clinician review: ${event.detail}`,
      }]);
  };

  const rememberLiveSession = (id) => {
    if (!id) return;
    window.localStorage.setItem('neurova:last-live-session', id);
    setLiveSessionId(id);
  };

  const openReview = (event, editing = false) => {
    setReviewEvent(event);
    setReviewDetail(event.detail);
    setReviewEditing(editing);
  };

  const generateNote = async () => {
    if (events.some((event) => event.status === 'pending')) return;
    setApiError('');
    try {
      const result = await requestCaseApi(`/cases/${caseId}/note`, { method: 'POST' });
      setDraftText(result.content);
      setNoteId(result.id);
      setDraftSaved(false);
      setWorkflowStep(3);
    } catch (error) {
      setApiError(`Could not generate the validated note: ${error.message}`);
    }
  };

  const saveDraft = async () => {
    setApiError('');
    try {
      const result = await requestCaseApi(`/cases/${caseId}/note`, {
        method: 'POST',
        body: JSON.stringify({ content: draftText }),
      });
      setNoteId(result.id);
      setDraftText(result.content);
      setDraftSaved(true);
      setNoteReviewed(false);
      setSignatureConfirmed(false);
    } catch (error) {
      setApiError(`Could not save the note: ${error.message}`);
    }
  };

  const completeNoteReview = async () => {
    setApiError('');
    try {
      const savedNote = await requestCaseApi(`/cases/${caseId}/note`, {
        method: 'POST',
        body: JSON.stringify({ content: draftText }),
      });
      setNoteId(savedNote.id);
      setDraftText(savedNote.content);
      setDraftSaved(true);
      await requestCaseApi(`/cases/${caseId}/note/sign?reviewer=${encodeURIComponent(patient.surgeon)}`, {
        method: 'POST',
      });
      setNoteReviewed(true);
      setWorkflowStep(4);
    } catch (error) {
      setApiError(`Could not sign the note: ${error.message}`);
    }
  };

  const exportDraft = () => {
    const file = new Blob([draftText], { type: 'text/plain;charset=utf-8' });
    downloadLocalFile(file, 'operative-note-demo.txt');
  };

  const exportCaseBundle = () => {
    const bundle = {
      caseId: patient.caseId,
      syntheticDemoData: true,
      generatedAt: new Date().toISOString(),
      patient: { name: patient.name, id: patient.id, age: patient.age },
      procedure: patient.procedure,
      procedureDate,
      patientContext: caseContext,
      attachedReports: caseReports.map(({ file_url, ...report }) => report),
      operativeNoteDraft: draftText,
      events: events.map(({ id, time, title, detail, source, status, confidence }) => ({
        id, time, title, detail, source, status, confidence,
      })),
      handover: { receivingTeamMember: receiverName, acknowledged: handoverConfirmed },
      clinicianEnteredPostoperativeInstructions: postoperativeInstructions,
      clinicianEnteredMedicationOrders: medicationOrders.filter(hasMedicationOrderValues).map(({ id, ...order }) => order),
      followUpPlan: {
        daysAfterCloseout: followUpDays ? Number(followUpDays) : null,
        scheduledDate: followUpDays ? (followUpPlanDate || dateAfterDays(localDateString(new Date()), followUpDays)) : null,
      },
      addenda,
      followUpVisits,
      caseClosedAt: caseClosedAt || null,
      exportStatus: 'Local download only; no HIMS/EHR transmission configured.',
    };
    downloadLocalFile(new Blob([JSON.stringify(bundle, null, 2)], { type: 'application/json' }), 'case-closeout-demo.json');
    setExportDownloaded(true);
  };

  const downloadClinicalSummary = () => {
    const plannedDate = followUpDays ? (followUpPlanDate || dateAfterDays(localDateString(new Date()), followUpDays)) : '';
    const eventRows = events.map((event) => (
      `<tr><td>${escapeHtml(event.time)}</td><td>${escapeHtml(event.title)}</td><td>${escapeHtml(event.detail)}</td><td>${escapeHtml(event.status)}</td></tr>`
    )).join('');
    const followUpRows = followUpVisits.map((visit) => (
      `<tr><td>${escapeHtml(formatDate(visit.visitDate))}</td><td>${escapeHtml(visit.visitType)}</td><td>${visit.status === 'scheduled' ? 'Scheduled' : 'Visited'}</td><td>${escapeHtml(visit.condition)}</td></tr>`
    )).join('');
    const enteredMedicationOrders = medicationOrders.filter(hasMedicationOrderValues);
    const medicationRows = enteredMedicationOrders.length
      ? enteredMedicationOrders.map((order) => {
        const complete = requiredMedicationOrderFields.every((field) => String(order[field]).trim());
        return `<tr><td>${escapeHtml(order.medication || '—')}</td><td>${escapeHtml(order.strength || '—')}</td><td>${escapeHtml(order.dose || '—')}</td><td>${escapeHtml(order.route || '—')}</td><td>${escapeHtml(order.frequency || '—')}</td><td>${escapeHtml(order.duration || '—')}</td><td>${escapeHtml(order.quantity || '—')}</td><td>${complete ? 'Clinician entered' : 'Incomplete · do not issue'}</td></tr>`;
      }).join('')
      : '<tr><td colspan="8">No medication orders entered by the clinician.</td></tr>';
    const instructions = postoperativeInstructions.trim()
      ? escapeHtml(postoperativeInstructions).replace(/\r?\n/g, '<br>')
      : 'No post-operative instructions entered by the clinician.';
    const duration = `${String(Math.floor(elapsed / 3600)).padStart(2, '0')}:${String(Math.floor((elapsed % 3600) / 60)).padStart(2, '0')}:${String(elapsed % 60).padStart(2, '0')}`;
    const allergySummary = caseContext.allergies.length
      ? caseContext.allergies.map((allergy) => `${allergy.substance} · ${allergy.reaction}`).join('; ')
      : 'No allergy entry recorded in the available synthetic context.';
    const reportRows = caseReports.length
      ? caseReports.map((report) => `<tr><td>${escapeHtml(formatReportType(report.type))}</td><td>${escapeHtml(report.title)}</td><td>${escapeHtml(report.recorded_on || 'Date not recorded')}</td><td>${escapeHtml(report.summary || 'No typed summary')}</td></tr>`).join('')
      : '<tr><td colspan="4">No reports attached.</td></tr>';
    const documentHtml = `<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>Surgical case summary · ${escapeHtml(patient.caseId)}</title>
  <style>
    :root{font-family:Arial,sans-serif;color:#203638;background:#edf2f2;font-size:12px}
    *{box-sizing:border-box}body{margin:0;padding:28px}.sheet{max-width:900px;margin:0 auto;background:#fff;border:1px solid #d5e0df;padding:34px}
    .demo{margin:-34px -34px 26px;padding:9px 34px;background:#fff3dc;color:#815c2e;font-size:10px;font-weight:700;letter-spacing:.08em;text-align:center}
    header{display:flex;justify-content:space-between;align-items:flex-start;gap:20px;border-bottom:2px solid #187d74;padding-bottom:18px}
    .brand{color:#17665f;font-size:19px;font-weight:700}.brand small{display:block;margin-top:4px;color:#718486;font-size:9px;letter-spacing:.12em}
    h1{margin:20px 0 5px;font-size:23px}h2{margin:22px 0 10px;padding-bottom:7px;border-bottom:1px solid #dce6e5;color:#265a59;font-size:14px}
    .subtle{color:#708183;font-size:10px;line-height:1.55}.case-chip{border:1px solid #c8dcd8;border-radius:5px;padding:7px 10px;color:#28766e;font-weight:700}
    .grid{display:grid;grid-template-columns:repeat(3,1fr);gap:10px}.field{border:1px solid #e0e8e7;border-radius:5px;padding:10px}.field span{display:block;margin-bottom:5px;color:#778889;font-size:9px;text-transform:uppercase;letter-spacing:.05em}.field strong{font-size:11px}
    .notice{border-left:3px solid #b98b4b;background:#fffbf3;padding:10px 12px;color:#66573e;line-height:1.5}
    table{width:100%;border-collapse:collapse;font-size:10px}th{background:#f1f6f5;color:#607576;text-align:left}th,td{border-bottom:1px solid #e5eceb;padding:8px;vertical-align:top}td:last-child{text-transform:capitalize}
    .orders{min-height:60px;border:1px solid #dce6e5;border-radius:5px;padding:12px;line-height:1.65;white-space:normal}.signature{display:grid;grid-template-columns:1fr 1fr;gap:32px;margin-top:28px}.signature div{border-top:1px solid #7d8c8d;padding-top:7px;color:#718183;font-size:9px}
    footer{margin-top:24px;border-top:1px solid #dce6e5;padding-top:10px;color:#7a898a;font-size:9px;line-height:1.5}
    @media print{ :root{background:#fff}body{padding:0}.sheet{max-width:none;border:0;padding:18mm}.demo{margin:-18mm -18mm 12mm;padding:8px 18mm}h2{break-after:avoid}tr{break-inside:avoid} }
    @media(max-width:650px){body{padding:8px}.sheet{padding:18px}.demo{margin:-18px -18px 18px}.grid{grid-template-columns:1fr 1fr}header{flex-direction:column}}
  </style>
</head>
<body>
  <main class="sheet">
    <div class="demo">SYNTHETIC DEMONSTRATION · NOT A VALID PRESCRIPTION OR CLINICAL RECORD</div>
    <header><div class="brand">Neurova AI<small>OPERATING THEATRE CASE DOCUMENTATION</small></div><div class="case-chip">CASE ${escapeHtml(patient.caseId)}</div></header>
    <h1>Surgical Case Summary &amp; Clinician-Entered Orders</h1>
    <p class="subtle">Prepared ${escapeHtml(new Date().toLocaleString())} · Local demo export only · Not transmitted to HIMS / EHR</p>
    <h2>Patient &amp; procedure</h2>
    <section class="grid">
      <div class="field"><span>Patient</span><strong>${escapeHtml(patient.name)} · ${patient.age} ${patient.sex}</strong></div>
      <div class="field"><span>Patient identifier</span><strong>${escapeHtml(patient.id)}</strong></div>
      <div class="field"><span>Procedure date / location</span><strong>${escapeHtml(formatDate(procedureDate))} · ${escapeHtml(patient.location)}</strong></div>
      <div class="field"><span>Clinical indication</span><strong>Not documented in the available patient context</strong></div>
      <div class="field"><span>Procedure</span><strong>${escapeHtml(patient.procedure)}</strong></div>
      <div class="field"><span>Lead surgeon</span><strong>${escapeHtml(patient.surgeon)}</strong></div>
      <div class="field"><span>Anaesthesia</span><strong>${escapeHtml(patient.anesthetist)}</strong></div>
    </section>
    <div class="notice" style="margin-top:10px"><strong>Allergy entries:</strong> ${escapeHtml(allergySummary)} · Confirm against the source record.</div>
    <h2>Attached reports</h2>
    <table><thead><tr><th>Type</th><th>Title</th><th>Date</th><th>Typed summary</th></tr></thead><tbody>${reportRows}</tbody></table>
    <h2>Operative summary</h2>
    <section class="grid">
      <div class="field"><span>Case duration</span><strong>${duration}</strong></div>
      <div class="field"><span>Estimated blood loss</span><strong>${escapeHtml(confirmedBloodLoss?.detail || 'Not documented')}</strong></div>
      <div class="field"><span>Documentation status</span><strong>${events.filter((event) => event.status === 'pending').length ? 'Review required' : 'Reconciled in demo'}</strong></div>
    </section>
    <h2>Reconciled event record</h2>
    <table><thead><tr><th>Time</th><th>Event</th><th>Recorded detail</th><th>Disposition</th></tr></thead><tbody>${eventRows}</tbody></table>
    <h2>Clinician-entered medication orders</h2>
    <table><thead><tr><th>Medication</th><th>Strength</th><th>Dose</th><th>Route</th><th>Frequency</th><th>Duration</th><th>Quantity</th><th>Status</th></tr></thead><tbody>${medicationRows}</tbody></table>
    <h2>Clinician-entered post-operative instructions</h2>
    <div class="orders">${instructions}</div>
    <p class="subtle">No medication or treatment recommendation is generated by this prototype. Verify any entered orders through the authorized prescribing workflow.</p>
    <h2>Follow-up plan</h2>
    <section class="grid">
      <div class="field"><span>Interval entered by clinician</span><strong>${followUpDays ? `${escapeHtml(followUpDays)} days after closeout` : 'Not specified'}</strong></div>
      <div class="field"><span>Planned date</span><strong>${escapeHtml(formatDate(plannedDate))}</strong></div>
      <div class="field"><span>Tracker status</span><strong>${plannedDate ? (caseClosedAt ? 'Scheduled in demo follow-up tracker' : 'Will be added to tracker on closeout') : 'No visit scheduled'}</strong></div>
    </section>
    <h2>Follow-up visit history</h2>
    <table><thead><tr><th>Date</th><th>Visit</th><th>Status</th><th>Clinician-entered condition / note</th></tr></thead><tbody>${followUpRows}</tbody></table>
    <h2>Closeout &amp; handover</h2>
    <section class="grid">
      <div class="field"><span>Review acknowledgement</span><strong>${escapeHtml(signerName)} · demo acknowledgement only</strong></div>
      <div class="field"><span>Receiving team</span><strong>${escapeHtml(receiverName || 'Not recorded')}</strong></div>
      <div class="field"><span>Case closeout time</span><strong>${escapeHtml(caseClosedAt || 'Not yet closed')}</strong></div>
    </section>
    <div class="signature"><div>Authorized clinician signature (not captured in this demo)</div><div>Date / time</div></div>
    <footer>This synthetic prototype document is for interface demonstration only. It is not a prescription, discharge order, authenticated signature, or substitute for the official patient record. Verify all clinical details and use approved hospital systems.</footer>
  </main>
</body>
</html>`;
    downloadLocalFile(new Blob([documentHtml], { type: 'text/html;charset=utf-8' }), 'surgical-case-summary-demo.html');
    setClinicalDocumentDownloaded(true);
  };

  const completeCaseCloseout = () => {
    if (!noteReviewed || !signatureConfirmed || !signerName.trim() ||
      !handoverConfirmed || !receiverName.trim() ||
      events.some((event) => event.status === 'pending') ||
      medicationOrders.some(hasIncompleteMedicationOrder) ||
      (followUpDays && (!Number.isInteger(Number(followUpDays)) || Number(followUpDays) < 1 || Number(followUpDays) > 365)) ||
      caseClosedAt) return;
    const completedAt = new Date();
    setCaseClosedAt(completedAt.toLocaleString());
    if (followUpDays) {
      const scheduledDate = dateAfterDays(localDateString(completedAt), followUpDays);
      if (scheduledDate) {
        const scheduledVisit = {
          id: `scheduled-followup-${Date.now()}`,
          visitDate: scheduledDate,
          visitType: `Post-operative follow-up · ${followUpDays} days`,
          condition: 'Scheduled at case closeout. No visit findings have been recorded.',
          status: 'scheduled',
          followUpDays: Number(followUpDays),
          daysFromCloseout: Number(followUpDays),
          clinician: signerName,
          syntheticDemoData: true,
        };
        setFollowUpPlanDate(scheduledDate);
        setFollowUpVisits((current) => [scheduledVisit, ...current]);
        setSelectedFollowUpId(scheduledVisit.id);
      }
    }
  };

  const addAuditEntry = () => {
    const text = addendumText.trim();
    if (!text || !caseClosedAt) return;
    setAddenda((current) => [...current, {
      id: `${Date.now()}-${current.length}`,
      author: signerName,
      time: new Date().toLocaleString(),
      text,
    }]);
    setAddendumText('');
  };

  const addMedicationOrder = () => {
    setMedicationOrders((current) => [...current, {
      id: `medication-${Date.now()}-${current.length}`,
      medication: '',
      strength: '',
      dose: '',
      route: '',
      frequency: '',
      duration: '',
      quantity: '',
    }]);
  };

  const updateMedicationOrder = (id, field, value) => {
    setMedicationOrders((current) => current.map((order) => (
      order.id === id ? { ...order, [field]: value } : order
    )));
  };

  const removeMedicationOrder = (id) => {
    setMedicationOrders((current) => current.filter((order) => order.id !== id));
  };

  const saveFollowUpVisit = (visit) => {
    const { completedScheduleId, ...visitDetails } = visit;
    const record = {
      ...visitDetails,
      id: completedScheduleId || `${Date.now()}-${followUpVisits.length}`,
      clinician: patient.surgeon,
      status: 'attended',
      syntheticDemoData: true,
    };
    setFollowUpVisits((current) => completedScheduleId
      ? current.map((item) => item.id === completedScheduleId ? record : item)
      : [record, ...current]);
    setSelectedFollowUpId(record.id);
  };

  const sendMessage = async (event, overrideText, speakResponse = false) => {
    event?.preventDefault();
    const text = (overrideText ?? chatInput).trim();
    if (!text) return;
    setChatMessages((current) => [...current, { role: 'user', text }]);
    setChatInput('');
    try {
      const result = await requestCaseApi(`/cases/${caseId}/qa`, {
        method: 'POST',
        body: JSON.stringify({ question: text }),
      });
      const response = [
        result.answer,
        `Source: ${result.source}`,
        `Status: ${result.status}`,
        `Last updated: ${result.last_updated}`,
      ].join('\n');
      setChatMessages((current) => [...current, {
        role: 'assistant',
        text: response,
      }]);
      if (speakResponse) speakLocalReply(result.answer);
    } catch (error) {
      setChatMessages((current) => [...current, {
        role: 'assistant',
        text: `Could not answer from the case record: ${error.message}`,
      }]);
    }
  };

  const speakLocalReply = (text) => {
    const localVoice = window.speechSynthesis?.getVoices().find((voice) => voice.localService);
    if (!localVoice || !window.SpeechSynthesisUtterance) {
      setChatMessages((current) => [...current, {
        role: 'assistant',
        text: 'No device-provided offline voice is available; VEGA replied in text only.',
      }]);
      return;
    }
    window.speechSynthesis.cancel();
    const utterance = new window.SpeechSynthesisUtterance(text);
    utterance.voice = localVoice;
    utterance.onerror = () => setChatMessages((current) => [...current, {
      role: 'assistant',
      text: 'The device could not play VEGA’s spoken reply. The text response is still available above.',
    }]);
    window.speechSynthesis.speak(utterance);
  };

  const handleVoiceTranscript = (transcript) => {
    const addressedQuestion = transcript.match(/^\s*(?:hey\s+)?vega[\s,:-]+(.+)/i)?.[1]?.trim();
    if (addressedQuestion) sendMessage(null, addressedQuestion, voiceRepliesEnabled);
  };

  const navItems = [
    { label: 'Pre-op context', icon: Users, step: 0 },
    { label: 'Live case', icon: Activity, step: 1 },
    { label: 'Review queue', icon: ClipboardList, step: 2 },
    { label: 'Operative note', icon: FileText, step: 3 },
    { label: 'Case summary', icon: LayoutDashboard, step: 4 },
    { label: 'Closeout & handover', icon: Check, step: 5 },
    { label: 'Follow-up', icon: CalendarDays, workspace: 'followup' },
  ];

  return (
    <div className="app-shell">
      {sidebarOpen && <button className="sidebar-backdrop" aria-label="Close menu" onClick={() => setSidebarOpen(false)} />}
      <aside className={`sidebar ${sidebarOpen ? 'open' : ''}`}>
        <div className="brand">
          <div className="brand-mark"><Stethoscope size={21} /></div>
          <div><strong>Neurova</strong><span>AI OPERATING ASSISTANT</span></div>
        </div>
        <nav className="nav-list" aria-label="Main navigation">
          {navItems.map(({ label, icon: Icon, step, workspace }) => (
            <button
              key={label}
              className={(workspace ? activeWorkspace === workspace : activeWorkspace === 'case' && workflowStep === step) ? 'nav-item active' : 'nav-item'}
              disabled={workspace
                ? liveCaptureActive
                : step > workflowStep || (caseClosedAt && step !== workflowStep) || (liveCaptureActive && step !== workflowStep)}
              onClick={() => {
                setSidebarOpen(false);
                if (workspace) {
                  setActiveWorkspace(workspace);
                } else if (step <= workflowStep && (!caseClosedAt || step === workflowStep)) {
                  setActiveWorkspace('case');
                  setWorkflowStep(step);
                }
              }}
            >
              <Icon size={18} /><span>{label}</span>
              {(workspace ? activeWorkspace === workspace : activeWorkspace === 'case' && workflowStep === step) && <span className="live-dot" />}
            </button>
          ))}
        </nav>
        <div className="sidebar-footer">
          <button className="nav-item"><CircleHelp size={18} /><span>Help &amp; support</span></button>
          <button className="nav-item"><Settings size={18} /><span>Settings</span></button>
          <div className="clinician">
            <div className="avatar">{getInitials(patient.surgeon)}</div>
            <div><strong>{patient.surgeon}</strong><span>Lead Surgeon</span></div>
            <MoreHorizontal size={17} />
          </div>
        </div>
      </aside>

      <main className="main">
        <header className="topbar">
          <div className="topbar-left">
            <button className="icon-button mobile-menu" onClick={() => setSidebarOpen(true)} aria-label="Open menu"><Menu size={20} /></button>
            <div className="breadcrumb"><span>{activeWorkspace === 'followup' ? 'Follow-up' : ['Pre-op context', 'Live case', 'Review queue', 'Operative note', 'Case summary', 'Closeout & handover'][workflowStep]}</span><ChevronRight size={15} /><strong>{patient.location}</strong></div>
          </div>
          <div className="topbar-actions">
            <span className="environment-badge"><i /> Prototype · demo patient</span>
            <div className={`session-clock ${sessionEnded ? 'ended' : ''}`}><span className="pulse" /><span>{workflowStep === 0 ? 'CASE NOT STARTED' : sessionEnded ? 'CASE ENDED' : 'CASE IN PROGRESS'}</span>{workflowStep > 0 && <strong>{timeString}</strong>}</div>
            <button className="icon-button" aria-label="Notifications" onClick={() => setNotifyOpen((value) => !value)}><Bell size={19} /><span className="notification-dot" /></button>
            <button className="secondary-action reset-demo-button" onClick={resetDemoCase} disabled={liveCaptureActive}>Reset demo</button>
            {notifyOpen && (
              <div className="notifications">
                <strong>Notifications</strong>
                <p><span className="notice-icon warning"><AlertTriangle size={14} /></span>Event awaiting verification</p>
                <p><span className="notice-icon"><Check size={14} /></span>Patient context synchronized</p>
              </div>
            )}
          </div>
        </header>

        <div className="content">
          <section className="patient-card">
            <button className="back-button" aria-label="Back"><ArrowLeft size={18} /></button>
            <div className="patient-main">
              <div className="patient-avatar">{getInitials(patient.name)}</div>
              <div className="patient-name">
                <div><h1>{patient.name}</h1><span className={`status-tag ${sessionEnded ? 'ended' : ''}`}>{workflowStep === 0 ? 'Pre-op review' : sessionEnded ? 'Case ended' : 'Case active'}</span></div>
                <p>{patient.age} · {patient.sex} <span>•</span> {patient.id}</p>
              </div>
            </div>
            <div className="procedure-info">
              <span>Current procedure</span>
              <strong>{patient.procedure}</strong>
              <p><span>{patient.location}</span><span>{patient.surgeon}</span></p>
            </div>
            <button className="icon-button patient-more" aria-label="More patient actions"><MoreHorizontal size={20} /></button>
          </section>
          {apiError && <p className="capture-error case-api-alert" role="alert">{apiError}</p>}
          {failureAlert && <p className="failure-banner" role="status"><AlertTriangle size={15} />{failureAlert}</p>}

          {activeWorkspace === 'case' && <nav className="workflow-stepper" aria-label="Case workflow">
            {['Pre-op context', 'Live case', 'Review queue', 'Operative note', 'Case summary', 'Closeout & handover'].map((step, index) => (
              <button
                key={step}
                className={`${workflowStep === index ? 'current' : ''} ${workflowStep > index ? 'complete' : ''}`}
                disabled={index > workflowStep || (caseClosedAt && index !== workflowStep) || (liveCaptureActive && index !== workflowStep)}
                onClick={() => {
                  if (!caseClosedAt) setWorkflowStep(index);
                }}
              >
                <span>{workflowStep > index ? <Check size={13} /> : `0${index + 1}`}</span>{step}
              </button>
            ))}
          </nav>}

          {activeWorkspace === 'case' && workflowStep === 0 && (
            <PreOpContext
              identityVerified={identityVerified}
              onVerify={() => setIdentityVerified(true)}
              onStart={startCase}
              patient={patient}
              patientContext={caseContext}
              intakeInfo={intakeInfo}
              reports={caseReports}
              reportsLoading={reportsLoading}
              onSaveContext={savePatientContext}
              onUploadReport={uploadPatientReport}
            />
          )}

          {activeWorkspace === 'case' && workflowStep === 1 && <section className="dashboard-grid">
            <div className="left-column">
              <div className="section-tabs">
                {['Timeline', 'Procedure', 'Details', 'Media'].map((tab) => (
                  <button key={tab} className={activeTab === tab ? 'tab active' : 'tab'} onClick={() => setActiveTab(tab)}>
                    {tab}
                    {tab === 'Timeline' && <span className="tab-count">{events.length}</span>}
                  </button>
                ))}
              </div>

              {activeTab === 'Timeline' && (
                <div className="timeline-card card">
                  <div className="card-header">
                    <div><span className="eyebrow">Surgical timeline</span><h2>Recorded events</h2></div>
                    <div className="timeline-toolbar">
                      <span className={`connection-indicator ${connectionStatus}`}><i /> WebSocket {connectionStatus}</span>
                      <select className="failure-select" defaultValue="" onChange={injectFailure} aria-label="Inject demo failure">
                        <option value="">Debug: failure state</option>
                        <option value="video_lost">Video lost</option>
                        <option value="mic_noisy">Microphone noisy</option>
                        <option value="hims_stale">HIMS stale</option>
                        <option value="ai_offline">AI offline</option>
                        <option value="wrong_patient">Wrong patient</option>
                        <option value="laterality_conflict">Laterality conflict</option>
                        <option value="duplicate">Duplicate</option>
                        <option value="late_event">Late event</option>
                      </select>
                      <button className="primary-action" onClick={simulateEvents} disabled={simulationActive || caseStatus !== 'in_progress'}>
                        {simulationActive ? 'Simulation running…' : 'Simulate 90-second feed'}
                      </button>
                    </div>
                    <div className="filter-wrap">
                      <select value={filter} onChange={(e) => setFilter(e.target.value)} aria-label="Filter events">
                        <option>All</option>
                        <option>Procedure</option>
                        <option>Medication</option>
                        <option>Milestone</option>
                        <option>Implant</option>
                      </select>
                      <ChevronDown size={15} />
                    </div>
                  </div>
                  <div className="timeline">
                    {filteredEvents.map((item) => (
                      <div className="timeline-row" key={item.id}>
                        <div className="timeline-time">{item.time}</div>
                        <div className={`event-node ${item.type}`}><span /></div>
                        <div className="event-content">
                          <div className="event-heading">
                            <div><strong>{item.title}</strong>{item.status === 'pending' && <span className="review-tag">Review</span>}{item.status === 'observed' && <span className="review-tag">AI observed</span>}</div>
                            {item.status === 'verified' ? (
                              <button className="source-button" onClick={() => openReview(item)}><Eye size={13} /> View source</button>
                            ) : (
                              <button className="verify-button" onClick={() => openReview(item)}>Review</button>
                            )}
                          </div>
                          <p>{item.detail}</p>
                          <span className="source">{item.source}{item.stage ? ` · ${item.stage}` : ''}</span>
                        </div>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {activeTab === 'Procedure' && (
                <div className="card procedure-card">
                  <div className="card-header"><div><span className="eyebrow">Surgical plan</span><h2>Procedure progress</h2></div><strong className="progress-count">{caseProcedureSteps.filter((step) => step.state === 'done').length} of 5 confirmed</strong></div>
                  <div className="progress-track"><span style={{ width: `${caseProcedureSteps.filter((step) => step.state === 'done').length * 20}%` }} /></div>
                  <div className="steps">
                    {caseProcedureSteps.map((step, index) => (
                      <div className={`step ${step.state}`} key={step.name}>
                        <div className="step-marker">{step.state === 'done' ? <Check size={15} /> : index + 1}</div>
                        <div><strong>{step.name}</strong><span>{step.time}</span></div>
                      </div>
                    ))}
                  </div>
                </div>
              )}

              {activeTab === 'Details' && (
                <div className="card details-card">
                  <div className="card-header"><div><span className="eyebrow">Patient context</span><h2>Procedure details</h2></div></div>
                  <dl>
                    <div><dt>Known allergies</dt><dd>{caseContext.allergies.length ? caseContext.allergies.map(({ substance, reaction }) => reaction ? `${substance} · ${reaction}` : substance).join('; ') : 'No allergy entry recorded in the available synthetic context.'}</dd></div>
                    <div><dt>Pre-operative diagnosis</dt><dd>Not documented in the available patient context</dd></div>
                    <div><dt>Lead surgeon</dt><dd>{patient.surgeon}</dd></div>
                    <div><dt>Anesthetist</dt><dd>{patient.anesthetist}</dd></div>
                  </dl>
                </div>
              )}

              {(
                <div style={{ display: activeTab === 'Media' ? 'block' : 'none' }}>
                  <div className="card media-card webcam-card">
                    <div className="card-header">
                      <div><span className="eyebrow">Live operation stream</span><h2>{liveCaptureActive ? 'Live video + audio analysis active' : 'Camera and microphone capture'}</h2></div>
                    </div>
                    <div className="media-body">
                      <LiveCapture
                        onEvidence={receiveLiveEvidence}
                        onTranscript={handleVoiceTranscript}
                        onSessionChange={rememberLiveSession}
                        onActiveChange={setLiveCaptureActive}
                        disabled={liveCaptureActive}
                      />
                    </div>
                  </div>
                  <div className="card media-card">
                    <div className="card-header">
                      <div><span className="eyebrow">Recorded video demo</span><h2>Replay a video with local AI review</h2></div>
                    </div>
                    <div className="media-body video-analysis-body">
                      <LiveVideoDemo
                        onEvidence={receiveLiveEvidence}
                        onSessionChange={rememberLiveSession}
                        onActiveChange={setLiveCaptureActive}
                        disabled={liveCaptureActive}
                      />
                    </div>
                  </div>
                </div>
              )}

              <div className="quick-stats">
                <div className="stat-card"><div className="stat-icon teal"><Activity size={18} /></div><div><span>Estimated blood loss</span><strong>{confirmedBloodLoss?.detail || 'Not documented'}</strong></div></div>
                <div className="stat-card"><div className="stat-icon blue"><PackageCheck size={18} /></div><div><span>Confirmed implant events</span><strong>{confirmedImplantCount}</strong></div></div>
                <div className="stat-card"><div className="stat-icon amber"><AlertTriangle size={18} /></div><div><span>Pending review</span><strong>{events.filter((event) => event.status === 'pending').length}</strong></div></div>
              </div>
            </div>

            <aside className="right-column">
              <div className="assistant-card">
                <div className="assistant-header">
                  <div className="ai-avatar"><Activity size={17} /></div>
                  <div><h2>VEGA assistant</h2><span><i /> {liveCaptureActive ? 'Local video + audio · say “Vega, …”' : liveSessionId ? 'Saved live-session context' : 'Demo context'}</span></div>
                  <button className="icon-button small" aria-label="Collapse assistant"><PanelLeftClose size={16} /></button>
                </div>
                <label className="voice-replies-toggle" title="Only browser/device voices marked as local are used.">
                  <input
                    type="checkbox"
                    checked={voiceRepliesEnabled}
                    disabled={!localVoiceAvailable}
                    onChange={(event) => setVoiceRepliesEnabled(event.target.checked)}
                  />
                  <span>{localVoiceAvailable ? 'Speak VEGA replies with device voice' : 'No offline device voice detected'}</span>
                </label>
                <div className="suggestions">
                  {['Allergies', 'Blood loss', 'Next step'].map((item) => (
                    <button
                      key={item}
                      onClick={() => sendMessage(null, item === 'Allergies'
                        ? 'Does the patient have any known allergies?'
                        : item === 'Blood loss'
                          ? 'What is the current blood loss?'
                          : 'What is the next procedure step?')}
                    >
                      {item}
                    </button>
                  ))}
                </div>
                <div className="chat-messages">
                  {chatMessages.map((message, index) => (
                    <div className={`message ${message.role}`} key={index}>{message.text}</div>
                  ))}
                  <div ref={chatEndRef} />
                </div>
                <form className="chat-form" onSubmit={sendMessage}>
                  <input value={chatInput} onChange={(e) => setChatInput(e.target.value)} placeholder="Ask VEGA about this case..." aria-label="Message VEGA" />
                  <button type="button" className="mic-button" aria-label="Start voice input"><Mic size={17} /></button>
                  <button type="submit" className="send-button" aria-label="Send message"><ChevronRight size={18} /></button>
                </form>
              </div>

              <div className="session-controls">
                {sessionEnded ? (
                  <>
                    <button className="session-ended-button" disabled><Check size={15} /> Session ended</button>
                    <button className="end-button" onClick={() => setWorkflowStep(2)}><ClipboardList size={14} /> Review queue</button>
                  </>
                ) : (
                  <>
                    <button className={sessionRunning ? 'pause-button' : 'resume-button'} onClick={() => setSessionRunning((value) => !value)}>
                      {sessionRunning ? <><X size={16} /> Pause capture</> : <><Play size={16} /> Resume capture</>}
                    </button>
                    <button className="end-button" onClick={endSession} disabled={liveCaptureActive || simulationActive} title={liveCaptureActive ? 'Stop live capture before ending the case' : simulationActive ? 'Wait for the scripted feed to finish' : undefined}>End session</button>
                  </>
                )}
              </div>
            </aside>
          </section>}

          {activeWorkspace === 'case' && workflowStep === 2 && (
            <ReviewQueue
              events={events}
              patient={patient}
              notePreview={buildDraftNote(events, patient)}
              onAccept={verifyEvent}
              onReject={rejectEvent}
              onEdit={(event) => openReview(event, true)}
              onEvidence={(event) => openReview(event)}
              onGenerate={generateNote}
            />
          )}

          {activeWorkspace === 'case' && workflowStep === 3 && (
            <OperativeNote
              patient={patient}
              note={draftText}
              onChange={(value) => {
                setDraftText(value);
                setDraftSaved(false);
                setNoteReviewed(false);
                setSignatureConfirmed(false);
              }}
              onSave={saveDraft}
              saved={draftSaved}
              onExport={exportDraft}
              onSign={completeNoteReview}
              readOnly={Boolean(caseClosedAt)}
              onReadOnlyBack={() => setWorkflowStep(4)}
            />
          )}

          {activeWorkspace === 'case' && workflowStep === 4 && (
            <CaseSummary
              patient={patient}
              events={events}
              elapsed={elapsed}
              signed={noteReviewed}
              onBack={() => setWorkflowStep(3)}
              onContinue={() => setWorkflowStep(5)}
            />
          )}

          {activeWorkspace === 'case' && workflowStep === 5 && (
            <CaseCloseout
              patient={patient}
              patientContext={caseContext}
              events={events}
              noteReviewed={noteReviewed}
              signerName={signerName}
              onSignerNameChange={setSignerName}
              signatureConfirmed={signatureConfirmed}
              onSignatureChange={setSignatureConfirmed}
              receiverName={receiverName}
              onReceiverNameChange={setReceiverName}
              handoverConfirmed={handoverConfirmed}
              onHandoverChange={setHandoverConfirmed}
              exportDownloaded={exportDownloaded}
              clinicalDocumentDownloaded={clinicalDocumentDownloaded}
              onDownload={downloadClinicalSummary}
              onDownloadJson={exportCaseBundle}
              followUpDays={followUpDays}
              onFollowUpDaysChange={setFollowUpDays}
              followUpDate={plannedFollowUpDate ? formatDate(plannedFollowUpDate) : ''}
              postoperativeInstructions={postoperativeInstructions}
              onPostoperativeInstructionsChange={setPostoperativeInstructions}
              medicationOrders={medicationOrders}
              onAddMedicationOrder={addMedicationOrder}
              onUpdateMedicationOrder={updateMedicationOrder}
              onRemoveMedicationOrder={removeMedicationOrder}
              caseClosed={Boolean(caseClosedAt)}
              closedAt={caseClosedAt}
              onCloseCase={completeCaseCloseout}
              onFollowUp={() => setActiveWorkspace('followup')}
              addendumText={addendumText}
              onAddendumChange={setAddendumText}
              addenda={addenda}
              onAddendumSave={addAuditEntry}
              onSummary={() => setWorkflowStep(4)}
            />
          )}
          {activeWorkspace === 'followup' && (
            <FollowUpTracker
              patient={patient}
              visits={followUpVisits}
              selectedVisitId={selectedFollowUpId}
              onSelectVisit={setSelectedFollowUpId}
              onSaveVisit={saveFollowUpVisit}
              events={events}
            />
          )}
        </div>
      </main>
      {reviewEvent && (
        <div className="modal-backdrop" role="presentation" onMouseDown={(event) => {
          if (event.target === event.currentTarget) setReviewEvent(null);
        }}>
          <section className="review-modal" role="dialog" aria-modal="true" aria-labelledby="review-title">
            <div className="review-modal-header">
              <div><span className="eyebrow">Human verification</span><h2 id="review-title">{reviewEvent.title}</h2></div>
              <button className="icon-button" aria-label="Close review" onClick={() => setReviewEvent(null)}><X size={17} /></button>
            </div>
            <div className="review-modal-body">
              <div className="evidence-preview">
                {reviewEvent.evidenceUrl ? (
                  <img
                    className="captured-evidence-frame"
                    src={`${liveApiBaseUrl}${reviewEvent.evidenceUrl}`}
                    alt={`Captured frame for ${reviewEvent.title}`}
                  />
                ) : reviewEvent.caseEvent ? (
                  <div className="transcript-evidence">
                    <ClipboardList size={22} />
                    <strong>Source record · {reviewEvent.source}</strong>
                    <p>{reviewEvent.detail}</p>
                    <span>{reviewEvent.evidenceRef || 'No media attachment is available for this synthetic event.'}</span>
                  </div>
                ) : reviewEvent.source?.includes('room audio') ? (
                  <div className="transcript-evidence">
                    <Mic size={22} />
                    <strong>Local speech transcript</strong>
                    <p>{reviewEvent.detail}</p>
                    <span>Transcript only · verify the wording against the source before use.</span>
                  </div>
                ) : (
                  <SyntheticEvidenceReplay key={reviewEvent.id} event={reviewEvent} />
                )}
              </div>
              <div className="review-details">
                <dl>
                  <div>
                    <dt>Recorded detail</dt>
                    <dd>{reviewEditing ? (
                      <textarea className="review-detail-editor" value={reviewDetail} onChange={(event) => setReviewDetail(event.target.value)} aria-label="Edit event detail" />
                    ) : reviewEvent.detail}</dd>
                  </div>
                  <div><dt>Timestamp</dt><dd>{reviewEvent.time}</dd></div>
                  {reviewEvent.stage && <div><dt>Procedure stage</dt><dd>{reviewEvent.stage}</dd></div>}
                  <div><dt>Source</dt><dd>{reviewEvent.source}</dd></div>
                  <div><dt>Status</dt><dd><span className={reviewEvent.status === 'verified' ? 'status-verified' : 'status-review'}>{reviewEvent.status === 'verified' ? 'Confirmed' : reviewEvent.status === 'rejected' ? 'Rejected' : reviewEvent.status === 'observed' ? 'AI observed · unconfirmed' : 'Review required'}</span></dd></div>
                </dl>
                {liveReviewError && <p className="capture-error" role="alert">{liveReviewError}</p>}
              </div>
            </div>
            {(reviewEvent.status === 'pending' || reviewEvent.status === 'observed') && (
              <div className="review-actions">
                <button className="reject-button" onClick={() => setReviewEvent(null)}>Keep pending</button>
                <button className="reject-button" onClick={async () => {
                  if (await rejectEvent(reviewEvent.id)) setReviewEvent(null);
                }}>Reject</button>
                <button className="approve-button" onClick={async () => {
                  if (await verifyEvent(reviewEvent.id)) setReviewEvent(null);
                }}><Check size={15} /> {reviewEditing ? 'Save edit & accept' : 'Approve & verify'}</button>
              </div>
            )}
          </section>
        </div>
      )}
    </div>
  );
}

export default App;