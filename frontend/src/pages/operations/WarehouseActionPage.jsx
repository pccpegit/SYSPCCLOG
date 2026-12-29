import { useState, useEffect } from 'react';
import { useParams, useNavigate } from 'react-router-dom';
import {
  ArrowLeft,
  AlertCircle,
  CheckCircle2,
  XCircle,
  User,
  Building2,
  Calendar,
  MapPin,
  Package,
  ClipboardCheck,
  Truck,
  ArrowRight,
  Info,
  Warehouse,
  ShieldCheck,
  ShieldX,
  SendHorizonal,
} from 'lucide-react';
import { ROLES, STATUS } from '../../data/constants';
import { useAuth } from '../../context/useAuth';
import { getRequest, getRequests, getApprovals, performAction } from '../../api/requests';
import ApprovalChain from '../../components/requests/ApprovalChain';
import StatusBadge from '../../components/ui/StatusBadge';
import PriorityBadge from '../../components/ui/PriorityBadge';
import ConfirmModal from '../../components/ui/ConfirmModal';
import { DispatchTransferNotice, PendingSiteReception } from '../../components/almacen/transfers/DeliveryTransfer';
import { destinationChange, expectedDestinationMode, deliveryDestinationName, dispatchByTransferText } from '../../utils/transfers';
import { useToast } from '../../context/useToast';

// ─────────────────────────────────────────────────────────────────────────────
// Helpers
// ─────────────────────────────────────────────────────────────────────────────

function formatDate(dateStr) {
  if (!dateStr) return '—';
  return new Date(dateStr).toLocaleDateString('es-PE', {
    day: '2-digit', month: 'long', year: 'numeric',
  });
}

function formatCurrency(val) {
  if (!val && val !== 0) return '—';
  return `S/ ${Number(val).toLocaleString('es-PE')}`;
}

// ─────────────────────────────────────────────────────────────────────────────
// Loading spinner
// ─────────────────────────────────────────────────────────────────────────────

function LoadingSpinner() {
  return (
    <div className="flex items-center justify-center h-64">
      <div className="animate-spin rounded-full h-8 w-8 border-b-2 border-teal-600 dark:border-teal-400" />
    </div>
  );
}

// ─────────────────────────────────────────────────────────────────────────────
// InfoRow
// ─────────────────────────────────────────────────────────────────────────────

function InfoRow({ icon: Icon, label, value }) {
  return (
    <div className="flex gap-3 py-2.5 border-b border-gray-50 last:border-0">
      <Icon size={14} className="text-gray-400 mt-0.5 shrink-0" />
      <div className="min-w-0">
        <span className="text-xs text-gray-400">{label}: </span>
        <span className="text-sm text-gray-800 font-medium">{value || '—'}</span>
      </div>
    </div>
  );
}

// ─────────────────────────────────────────────────────────────────────────────
// Warehouse progress bar — 4 steps
// ─────────────────────────────────────────────────────────────────────────────

const WAREHOUSE_STEPS = [
  {
    key:      'reception',
    label:    'Recepción',
    statuses: [STATUS.PO_GENERATED, STATUS.IN_STOCK, STATUS.RECEIVING],
    icon:     Package,
  },
  {
    key:      'qc',
    label:    'Control Calidad',
    statuses: [STATUS.QUALITY_APPROVED, STATUS.QUALITY_REJECTED],
    icon:     ClipboardCheck,
  },
  {
    key:      'dispatch',
    label:    'Despacho',
    statuses: [STATUS.DISPATCHED_TO_SITE],
    icon:     Truck,
  },
  {
    key:      'delivery',
    label:    'Entrega',
    statuses: [STATUS.DELIVERED, STATUS.WAREHOUSE_UPDATED],
    icon:     CheckCircle2,
  },
];

function getWarehouseStepIndex(status) {
  // Completed statuses map to the step they finished, so mark the NEXT step as active
  if ([STATUS.DELIVERED, STATUS.WAREHOUSE_UPDATED].includes(status)) return 4; // all done
  if ([STATUS.DISPATCHED_TO_SITE].includes(status)) return 3;       // delivery is active
  if ([STATUS.QUALITY_APPROVED, STATUS.QUALITY_REJECTED].includes(status)) return 2; // dispatch active
  if ([STATUS.RECEIVING].includes(status)) return 1;                // QC is active
  // PO_GENERATED, IN_STOCK — reception is active
  return 0;
}

function WarehouseProgressBar({ currentStatus }) {
  const activeIdx = getWarehouseStepIndex(currentStatus);
  const allDone   = activeIdx >= WAREHOUSE_STEPS.length;

  return (
    <div className="bg-white rounded-xl border border-gray-200 shadow-sm p-5">
      <p className="text-xs font-semibold text-gray-400 uppercase tracking-wide mb-4">
        Etapa de Almacén
      </p>
      <div className="flex items-center gap-0">
        {WAREHOUSE_STEPS.map((step, idx) => {
          const StepIcon  = step.icon;
          const isDone    = allDone || idx < activeIdx;
          const isActive  = !allDone && idx === activeIdx;

          return (
            <div key={step.key} className="flex items-center flex-1 min-w-0">
              <div className="flex flex-col items-center shrink-0">
                <div
                  className={`w-9 h-9 rounded-full flex items-center justify-center border-2 transition-all ${
                    isDone
                      ? 'bg-teal-500 border-teal-500'
                      : isActive
                        ? 'bg-teal-600 dark:bg-teal-400 border-teal-600 dark:border-teal-400 ring-4 ring-teal-100 dark:ring-teal-500/30'
                        : 'bg-white border-gray-200'
                  }`}
                >
                  <StepIcon
                    size={16}
                    className={isDone || isActive ? 'text-white' : 'text-gray-300'}
                  />
                </div>
                <span
                  className={`mt-1.5 text-xs font-medium text-center leading-tight max-w-[70px] ${
                    isActive
                      ? 'text-teal-700 dark:text-teal-300'
                      : isDone
                        ? 'text-teal-500'
                        : 'text-gray-400'
                  }`}
                >
                  {step.label}
                </span>
              </div>

              {idx < WAREHOUSE_STEPS.length - 1 && (
                <div
                  className={`flex-1 h-0.5 mx-1 mt-[-1.25rem] ${
                    isDone ? 'bg-teal-400' : 'bg-gray-200'
                  }`}
                />
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

// ─────────────────────────────────────────────────────────────────────────────
// Items table — warehouse variant (no stock columns needed here)
// ─────────────────────────────────────────────────────────────────────────────

function ItemsTable({ items, qcChecked, onQcToggle, showQC }) {
  return (
    <div className="bg-white rounded-xl border border-gray-200 shadow-sm overflow-hidden">
      <div className="px-6 py-4 border-b border-gray-100">
        <h2 className="text-base font-semibold text-gray-800">
          Ítems del Requerimiento ({items.length})
        </h2>
        {showQC && (
          <p className="text-xs text-gray-400 mt-0.5">
            Marque los ítems con observaciones de calidad.
          </p>
        )}
      </div>
      <div className="overflow-x-auto">
        <table className="w-full text-sm">
          <thead>
            <tr className="bg-gray-50 border-b border-gray-100">
              {showQC && (
                <th className="py-2.5 px-4 text-center text-xs font-semibold text-gray-500 w-10">
                  Obs.
                </th>
              )}
              <th className="py-2.5 px-4 text-left text-xs font-semibold text-gray-500 w-8">#</th>
              <th className="py-2.5 px-4 text-left text-xs font-semibold text-gray-500">Descripción</th>
              <th className="py-2.5 px-4 text-right text-xs font-semibold text-gray-500">Cantidad</th>
              <th className="py-2.5 px-4 text-left text-xs font-semibold text-gray-500">Und.</th>
              <th className="py-2.5 px-4 text-left text-xs font-semibold text-gray-500 hidden md:table-cell">
                Especificaciones
              </th>
            </tr>
          </thead>
          <tbody>
            {items.map((item, idx) => {
              const lineNum = item.line_number ?? item.lineNumber ?? idx + 1;
              const hasIssue = qcChecked?.has(lineNum);
              return (
                <tr
                  key={lineNum}
                  className={`border-b border-gray-50 ${
                    hasIssue ? 'bg-red-50/60 dark:bg-red-500/10' : idx % 2 !== 0 ? 'bg-gray-50/40' : ''
                  }`}
                >
                  {showQC && (
                    <td className="py-3 px-4 text-center">
                      <input
                        type="checkbox"
                        checked={hasIssue || false}
                        onChange={() => onQcToggle(lineNum)}
                        className="w-4 h-4 rounded border-gray-300 text-red-500 focus:ring-red-400 cursor-pointer"
                      />
                    </td>
                  )}
                  <td className="py-3 px-4 text-gray-400 font-mono text-xs">{lineNum}</td>
                  <td className="py-3 px-4 text-gray-800 font-medium leading-snug">
                    {item.description}
                    {hasIssue && (
                      <span className="ml-2 text-xs font-medium text-red-600 dark:text-red-400 bg-red-100 dark:bg-red-500/10 px-1.5 py-0.5 rounded">
                        Con observación
                      </span>
                    )}
                  </td>
                  <td className="py-3 px-4 text-right text-gray-700 font-semibold">
                    {item.quantity}
                  </td>
                  <td className="py-3 px-4">
                    <span className="text-xs bg-gray-100 text-gray-600 px-2 py-0.5 rounded font-mono">
                      {item.unit}
                    </span>
                  </td>
                  <td className="py-3 px-4 text-gray-500 text-xs hidden md:table-cell leading-snug">
                    {item.specifications ?? '—'}
                  </td>
                </tr>
              );
            })}
            {items.length === 0 && (
              <tr>
                <td
                  colSpan={showQC ? 6 : 5}
                  className="py-8 text-center text-gray-400 italic text-sm"
                >
                  Sin ítems registrados.
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}

// ─────────────────────────────────────────────────────────────────────────────
// Shared sub-components
// ─────────────────────────────────────────────────────────────────────────────

function NotesField({ value, onChange, placeholder }) {
  return (
    <div>
      <label className="block text-sm font-semibold text-gray-700 mb-1.5">
        Notas / Observaciones
      </label>
      <textarea
        value={value}
        onChange={(e) => onChange(e.target.value)}
        rows={3}
        placeholder={placeholder ?? 'Observaciones, condiciones, referencias...'}
        className="w-full px-3 py-2 border border-gray-300 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-teal-500 hover:border-gray-400 transition-colors resize-none"
      />
      <p className="mt-1 text-xs text-gray-400">{value.length} / 500 caracteres</p>
    </div>
  );
}

function TextField({ label, value, onChange, placeholder }) {
  return (
    <div>
      <label className="block text-sm font-semibold text-gray-700 mb-1.5">{label}</label>
      <input
        type="text"
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
        className="w-full px-3 py-2 border border-gray-300 rounded-lg text-sm focus:outline-none focus:ring-2 focus:ring-teal-500 hover:border-gray-400 transition-colors"
      />
    </div>
  );
}

// ─────────────────────────────────────────────────────────────────────────────
// Action panels
// ─────────────────────────────────────────────────────────────────────────────

// PO_GENERATED or IN_STOCK — register physical reception
function ReceptionPanel({ submitting, notes, onNotes, guideNumber, onGuide, onAction }) {
  return (
    <div className="space-y-4">
      <div className="bg-amber-50 dark:bg-amber-500/10 border border-amber-200 dark:border-amber-500/30 rounded-xl p-4 flex gap-3">
        <Info size={16} className="text-amber-600 dark:text-amber-400 shrink-0 mt-0.5" />
        <div>
          <p className="text-sm font-semibold text-amber-800 dark:text-amber-300">Recepción Pendiente</p>
          <p className="text-xs text-amber-700 dark:text-amber-300 mt-0.5 leading-relaxed">
            Registre la recepción física de los materiales. Ingrese el número de guía de
            remision del proveedor.
          </p>
        </div>
      </div>

      <div className="bg-white rounded-xl border border-gray-200 shadow-sm p-6 space-y-4">
        <h2 className="text-sm font-semibold text-gray-700">Datos de Recepción</h2>

        <TextField
          label="Número de guía de remisión *"
          value={guideNumber}
          onChange={onGuide}
          placeholder="Ej. GR-2024-00123"
        />

        <NotesField
          value={notes}
          onChange={onNotes}
          placeholder="Estado del embalaje, condiciones de entrega, proveedor transportista..."
        />

        <button
          type="button"
          onClick={onAction}
          disabled={submitting || !guideNumber.trim()}
          className="w-full inline-flex items-center justify-center gap-2 px-4 py-3.5 bg-teal-600 text-white text-base font-bold rounded-xl hover:bg-teal-700 hover:shadow-lg transition-all duration-200 disabled:opacity-50 shadow-md"
        >
          <Warehouse size={20} />
          {submitting ? 'Procesando...' : 'Registrar Recepción de Materiales'}
        </button>

        {!guideNumber.trim() && (
          <p className="text-xs text-amber-600 dark:text-amber-400 text-center">
            Ingrese el número de guía de remisión para continuar.
          </p>
        )}
      </div>
    </div>
  );
}

// RECEIVING — quality control per item
function QualityControlPanel({ submitting, notes, onNotes, qcChecked, onApprove, onReject }) {
  const hasIssues = qcChecked.size > 0;

  return (
    <div className="space-y-4">
      <div className="bg-blue-50 dark:bg-blue-500/10 border border-blue-200 dark:border-blue-500/30 rounded-xl p-4 flex gap-3">
        <Info size={16} className="text-blue-600 dark:text-blue-400 shrink-0 mt-0.5" />
        <div>
          <p className="text-sm font-semibold text-blue-800 dark:text-blue-300">Control de Calidad</p>
          <p className="text-xs text-blue-700 dark:text-blue-300 mt-0.5 leading-relaxed">
            Revise cada ítem de la tabla. Marque los ítems con observaciones. Si todo está
            conforme, apruebe la calidad. Si hay problemas graves, genere el reclamo.
          </p>
        </div>
      </div>

      <div className="bg-white rounded-xl border border-gray-200 shadow-sm p-6 space-y-4">
        <h2 className="text-sm font-semibold text-gray-700">Resultado del Control de Calidad</h2>

        {hasIssues && (
          <div className="flex items-center gap-2 px-3 py-2 bg-red-50 dark:bg-red-500/10 border border-red-200 dark:border-red-500/30 rounded-lg">
            <AlertCircle size={14} className="text-red-500 shrink-0" />
            <p className="text-xs text-red-700 dark:text-red-300 font-medium">
              {qcChecked.size} ítem{qcChecked.size !== 1 ? 's' : ''} con observaciones marcado{qcChecked.size !== 1 ? 's' : ''}.
            </p>
          </div>
        )}

        <NotesField
          value={notes}
          onChange={onNotes}
          placeholder="Observaciones generales del control de calidad, condicion de los materiales..."
        />

        <button
          type="button"
          onClick={onApprove}
          disabled={submitting}
          className="w-full inline-flex items-center justify-center gap-2 px-4 py-3.5 bg-green-600 text-white text-base font-bold rounded-xl hover:bg-green-700 hover:shadow-lg transition-all duration-200 disabled:opacity-50 shadow-md"
        >
          <ShieldCheck size={20} />
          {submitting ? 'Procesando...' : 'Calidad Aprobada - Todo Conforme'}
        </button>

        <button
          type="button"
          onClick={onReject}
          disabled={submitting || !hasIssues}
          className="w-full inline-flex items-center justify-center gap-2 px-4 py-3.5 bg-red-600 text-white text-base font-bold rounded-xl hover:bg-red-700 hover:shadow-lg transition-all duration-200 disabled:opacity-50 shadow-md"
        >
          <ShieldX size={20} />
          {submitting ? 'Procesando...' : 'Calidad Rechazada - Generar Reclamo'}
        </button>

        {!hasIssues && (
          <p className="text-xs text-gray-400 text-center">
            Para rechazar por calidad, marque al menos un ítem con observaciones en la tabla.
          </p>
        )}
      </div>
    </div>
  );
}

// QUALITY_APPROVED — dispatch to site
function DispatchPanel({ transferTo, submitting, notes, onNotes, dispatchNumber, onDispatch, onAction }) {
  return (
    <div className="space-y-4">
      <div className="bg-indigo-50 dark:bg-indigo-500/10 border border-indigo-200 dark:border-indigo-500/30 rounded-xl p-4 flex gap-3">
        <Info size={16} className="text-indigo-600 dark:text-indigo-400 shrink-0 mt-0.5" />
        <div>
          <p className="text-sm font-semibold text-indigo-800 dark:text-indigo-300">Calidad Aprobada - Listo para Despacho</p>
          <p className="text-xs text-indigo-700 dark:text-indigo-300 mt-0.5 leading-relaxed">
            Los materiales pasaron el control de calidad. Registre el despacho al almacén de obra
            con la guía de despacho correspondiente.
          </p>
        </div>
      </div>

      <DispatchTransferNotice name={transferTo} />

      <div className="bg-white rounded-xl border border-gray-200 shadow-sm p-6 space-y-4">
        <h2 className="text-sm font-semibold text-gray-700">Datos de Despacho</h2>

        <TextField
          label="Numero de guia de despacho *"
          value={dispatchNumber}
          onChange={onDispatch}
          placeholder="Ej. GD-2024-00456"
        />

        <NotesField
          value={notes}
          onChange={onNotes}
          placeholder="Transportista, vehículo, observaciones de carga..."
        />

        <button
          type="button"
          onClick={onAction}
          disabled={submitting || !dispatchNumber.trim()}
          className="w-full inline-flex items-center justify-center gap-2 px-4 py-3.5 bg-blue-600 text-white text-base font-bold rounded-xl hover:bg-blue-700 hover:shadow-lg transition-all duration-200 disabled:opacity-50 shadow-md"
        >
          <Truck size={20} />
          {submitting ? 'Procesando...' : 'Despachar al almacén de obra'}
        </button>

        {!dispatchNumber.trim() && (
          <p className="text-xs text-amber-600 dark:text-amber-400 text-center">
            Ingrese el numero de guia de despacho para continuar.
          </p>
        )}
      </div>
    </div>
  );
}

// DISPATCHED_TO_SITE — site warehouse receives and delivers to requester
function SiteReceptionPanel({ req, items, submitting, notes, onNotes, onAction }) {
  const requester = req?.requested_by_name ?? req?.requestedByName ?? 'el solicitante';

  return (
    <div className="space-y-4">
      {/* Banner */}
      <div className="bg-teal-50 dark:bg-teal-500/10 border border-teal-200 dark:border-teal-500/30 rounded-xl p-4 flex gap-3">
        <Package size={16} className="text-teal-600 dark:text-teal-400 shrink-0 mt-0.5" />
        <div>
          <p className="text-sm font-semibold text-teal-800 dark:text-teal-300">Paso 16 — Entrega del Requerimiento al Solicitante</p>
          <p className="text-xs text-teal-700 dark:text-teal-300 mt-0.5 leading-relaxed">
            Los materiales fueron despachados desde Almacén Central. Reciba los materiales,
            verifique que estén completos y entréguelos a <strong>{requester}</strong>.
          </p>
        </div>
      </div>

      <PendingSiteReception transfers={req?.site_transfers} />

      {/* Items to deliver */}
      <div className="bg-white rounded-xl border border-gray-200 shadow-sm overflow-hidden">
        <div className="px-5 py-3 bg-gray-50 border-b border-gray-100">
          <p className="text-sm font-semibold text-gray-700">Materiales a Entregar ({items?.length ?? 0})</p>
        </div>
        <div className="divide-y divide-gray-50">
          {(items ?? []).map((item) => (
            <div key={item.id} className="px-5 py-3 flex items-center justify-between">
              <div className="min-w-0 flex-1">
                <p className="text-sm font-medium text-gray-800">{item.description}</p>
                <p className="text-xs text-gray-400">{item.quantity} {item.unit}</p>
              </div>
              <span className="text-xs bg-teal-100 dark:bg-teal-500/10 text-teal-700 dark:text-teal-300 px-2 py-0.5 rounded-full font-medium shrink-0 ml-3">
                Entregar
              </span>
            </div>
          ))}
        </div>
      </div>

      {/* Delivery info */}
      <div className="bg-white rounded-xl border border-gray-200 shadow-sm p-6 space-y-4">
        <div className="bg-blue-50 dark:bg-blue-500/10 border border-blue-200 dark:border-blue-500/30 rounded-lg p-3 flex items-center gap-3">
          <User size={16} className="text-blue-600 dark:text-blue-400 shrink-0" />
          <div>
            <p className="text-xs text-blue-600 dark:text-blue-400 font-medium">Entregar a:</p>
            <p className="text-sm font-bold text-blue-800 dark:text-blue-300">{requester}</p>
          </div>
        </div>

        <NotesField
          value={notes}
          onChange={onNotes}
          placeholder="Observaciones de la entrega: estado de los materiales, firma del solicitante, ubicación..."
        />

        <button
          type="button"
          onClick={onAction}
          disabled={submitting}
          className="w-full inline-flex items-center justify-center gap-2 px-4 py-3.5 bg-green-600 text-white text-base font-bold rounded-xl hover:bg-green-700 hover:shadow-lg transition-all duration-200 disabled:opacity-50 shadow-md"
        >
          <SendHorizonal size={20} />
          {submitting ? 'Procesando...' : 'Confirmar Entrega al Solicitante'}
        </button>

        <p className="text-xs text-gray-400 text-center">
          Se registrará la entrega y el solicitante podrá confirmar la conformidad del requerimiento.
        </p>
      </div>
    </div>
  );
}

// Terminal states — success
function DeliveredPanel({ navigate }) {
  return (
    <div className="bg-green-50 dark:bg-green-500/10 border border-green-300 dark:border-green-500/30 rounded-xl p-6 flex flex-col items-center text-center gap-3">
      <CheckCircle2 size={44} className="text-green-500" />
      <p className="text-base font-bold text-green-800 dark:text-green-300">Materiales entregados exitosamente</p>
      <p className="text-sm text-green-700 dark:text-green-300 max-w-xs leading-relaxed">
        La entrega ha sido confirmada. Se registró la recepción en obra del requerimiento.
      </p>
      <button
        type="button"
        onClick={() => navigate('/rq/warehouse')}
        className="mt-2 inline-flex items-center gap-2 px-5 py-2.5 bg-green-600 text-white text-sm font-semibold rounded-xl hover:bg-green-700 transition-colors"
      >
        Volver al Panel de Almacén
        <ArrowRight size={16} />
      </button>
    </div>
  );
}

// Terminal state — quality rejected
function QualityRejectedPanel({ navigate }) {
  return (
    <div className="bg-red-50 dark:bg-red-500/10 border border-red-300 dark:border-red-500/30 rounded-xl p-6 flex flex-col items-center text-center gap-3">
      <ShieldX size={44} className="text-red-400" />
      <p className="text-base font-bold text-red-800 dark:text-red-300">Materiales rechazados por calidad</p>
      <p className="text-sm text-red-700 dark:text-red-300 max-w-xs leading-relaxed">
        Se ha generado un reclamo al proveedor. El equipo de logística gestionará la devolución
        o reposición de los materiales.
      </p>
      <button
        type="button"
        onClick={() => navigate('/rq/warehouse')}
        className="mt-2 inline-flex items-center gap-2 px-5 py-2.5 bg-red-600 text-white text-sm font-semibold rounded-xl hover:bg-red-700 transition-colors"
      >
        Volver al Panel de Almacén
        <ArrowRight size={16} />
      </button>
    </div>
  );
}

// ─────────────────────────────────────────────────────────────────────────────
// Main page
// ─────────────────────────────────────────────────────────────────────────────

export default function WarehouseActionPage() {
  const { id }          = useParams();
  const navigate        = useNavigate();
  const { primaryRole } = useAuth();
  const { showToast }   = useToast();

  const [req,             setReq]             = useState(null);
  const [approvals,       setApprovals]       = useState([]);
  const [loading,         setLoading]         = useState(true);
  const [notFound,        setNotFound]        = useState(false);
  const [notes,           setNotes]           = useState('');
  const [guideNumber,     setGuideNumber]     = useState('');
  const [dispatchNumber,  setDispatchNumber]  = useState('');
  const [qcChecked,       setQcChecked]       = useState(new Set());
  const [submitting,      setSubmitting]      = useState(false);
  const [error,           setError]           = useState(null);
  const [confirmModal,    setConfirmModal]    = useState(null);

  function requestConfirm({ title, message, confirmText, confirmColor, icon, onConfirm }) {
    setConfirmModal({ title, message, confirmText, confirmColor, icon, onConfirm });
  }

  useEffect(() => {
    const fetchReq = async () => {
      try {
        let requestData = null;

        if (/^\d+$/.test(id)) {
          const { data } = await getRequest(id);
          requestData = data;
        } else {
          const { data } = await getRequests({ rq_number: id, page_size: 1 });
          const results  = data.results ?? [];
          if (results.length > 0) {
            const { data: full } = await getRequest(results[0].id);
            requestData = full;
          }
        }

        if (!requestData) {
          setNotFound(true);
        } else {
          setReq(requestData);
          try {
            const { data } = await getApprovals(requestData.id);
            setApprovals(data.results ?? data ?? []);
          } catch { /* non-fatal */ }
        }
      } catch (err) {
        console.error('Error fetching request:', err);
        setNotFound(true);
      } finally {
        setLoading(false);
      }
    };
    fetchReq();
  }, [id]);

  // QC checkbox toggle
  function handleQcToggle(lineNum) {
    setQcChecked((prev) => {
      const next = new Set(prev);
      if (next.has(lineNum)) {
        next.delete(lineNum);
      } else {
        next.add(lineNum);
      }
      return next;
    });
  }

  // Central action dispatcher
  async function doAction(actionData, successMessage) {
    setSubmitting(true);
    setError(null);
    try {
      await performAction(req.id, {
        ...actionData,
        comments: actionData.comments || notes.trim() || '',
      });
      showToast({ type: 'success', message: successMessage });
      setTimeout(() => navigate('/rq/warehouse'), 250);
    } catch (err) {
      console.error('Error performing action:', err);
      const changed = destinationChange(err);
      if (changed) setReq((prev) => ({ ...prev, delivery_destination: changed.destination }));
      const detail =
        changed?.message ??
        err?.response?.data?.detail ??
        err?.response?.data ??
        'Error al procesar la acción.';
      const msg = typeof detail === 'string' ? detail : JSON.stringify(detail);
      setError(msg);
      showToast({ type: 'error', message: msg });
      setSubmitting(false);
    }
  }

  // Determine acting role for each action
  function getActingRole(forceRole) {
    if (forceRole) return forceRole;
    return primaryRole ?? ROLES.CENTRAL_WAREHOUSE;
  }

  // Action handlers
  function handleReceived() {
    requestConfirm({
      title:        'Confirmar Recepción en Almacén',
      message:      '¿Confirma la recepción de los materiales en el Almacén Central? Se registrará la guía y la recepción.',
      confirmText:  'Sí, Registrar Recepción',
      confirmColor: 'bg-teal-600 hover:bg-teal-700',
      icon:         Package,
      onConfirm:    () => doAction(
        {
          action:      'RECEIVED',
          acting_role: getActingRole(ROLES.CENTRAL_WAREHOUSE),
          comments:    `Recibido. Guia: ${guideNumber.trim()}. ${notes.trim()}`.trim(),
        },
        'Recepción de materiales registrada correctamente.'
      ),
    });
  }

  function handleQualityApproved() {
    requestConfirm({
      title:        'Confirmar Aprobación de Calidad',
      message:      '¿Confirma que los materiales pasan el control de calidad y son conformes? El requerimiento avanzará a despacho.',
      confirmText:  'Sí, Aprobar Calidad',
      confirmColor: 'bg-green-600 hover:bg-green-700',
      icon:         ShieldCheck,
      onConfirm:    () => doAction(
        {
          action:      'QUALITY_APPROVED',
          acting_role: getActingRole(ROLES.CENTRAL_WAREHOUSE),
          comments:    notes.trim() || 'Control de calidad aprobado. Materiales conformes.',
        },
        'Calidad aprobada. El requerimiento avanza a despacho.'
      ),
    });
  }

  function handleQualityRejected() {
    requestConfirm({
      title:        'Confirmar Rechazo de Calidad',
      message:      '¿Confirma que los materiales no pasan el control de calidad? Se generará un reclamo al proveedor.',
      confirmText:  'Sí, Rechazar',
      confirmColor: 'bg-red-600 hover:bg-red-700',
      icon:         ShieldX,
      onConfirm:    () => doAction(
        {
          action:      'QUALITY_REJECTED',
          acting_role: getActingRole(ROLES.CENTRAL_WAREHOUSE),
          comments:    notes.trim() || `Materiales rechazados. Items con observaciones: ${Array.from(qcChecked).join(', ')}.`,
        },
        'Calidad rechazada. Reclamo generado al proveedor.'
      ),
    });
  }

  function handleDispatched() {
    requestConfirm({
      title:        'Confirmar Despacho a Obra',
      message:      deliveryDestinationName(req)
        ? `¿Confirma el despacho de los materiales al almacén de obra? ${dispatchByTransferText(deliveryDestinationName(req))}`
        : '¿Confirma el despacho de los materiales al almacén de obra? Se registrará la guía de despacho.',
      confirmText:  'Sí, Despachar',
      confirmColor: 'bg-blue-600 hover:bg-blue-700',
      icon:         SendHorizonal,
      onConfirm:    () => doAction(
        {
          action:      'DISPATCHED',
          acting_role: getActingRole(ROLES.CENTRAL_WAREHOUSE),
          comments:    `Despachado. Guia: ${dispatchNumber.trim()}. ${notes.trim()}`.trim(),
          ...expectedDestinationMode(req),
        },
        'Despacho al almacén de obra registrado correctamente.'
      ),
    });
  }

  function handleSiteReceived() {
    requestConfirm({
      title:        'Confirmar Recepción en Obra',
      message:      '¿Confirma la recepción de los materiales en el almacén de obra? Esta acción completará la entrega del requerimiento.',
      confirmText:  'Sí, Confirmar Entrega',
      confirmColor: 'bg-teal-600 hover:bg-teal-700',
      icon:         CheckCircle2,
      onConfirm:    () => doAction(
        {
          action:      'WAREHOUSE_RECORDS_UPDATED',
          acting_role: getActingRole(ROLES.SITE_WAREHOUSE),
          comments:    notes.trim() || 'Se registró la recepción en obra del requerimiento.',
        },
        'Recepción en obra confirmada. Entrega completada.'
      ),
    });
  }

  // ── Render ─────────────────────────────────────────────────────────────

  if (loading) return <LoadingSpinner />;

  if (notFound || !req) {
    return (
      <div className="flex flex-col items-center justify-center min-h-96 text-center">
        <AlertCircle size={48} className="text-red-300 mb-4" />
        <h2 className="text-xl font-bold text-gray-800">Requerimiento no encontrado</h2>
        <button
          onClick={() => navigate('/rq/warehouse')}
          className="mt-4 text-sm text-blue-600 dark:text-blue-400 hover:underline"
        >
          Volver al Panel de Almacén
        </button>
      </div>
    );
  }

  const rqNumber  = req.rq_number ?? req.rqNumber;
  const items     = req.items ?? [];
  const reqStatus = req.status;

  const showQC = reqStatus === STATUS.RECEIVING;

  function renderActionPanel() {
    switch (reqStatus) {
      case STATUS.PO_GENERATED:
      case STATUS.IN_STOCK:
        return (
          <ReceptionPanel
            submitting={submitting}
            notes={notes}
            onNotes={setNotes}
            guideNumber={guideNumber}
            onGuide={setGuideNumber}
            onAction={handleReceived}
          />
        );

      case STATUS.RECEIVING:
        return (
          <QualityControlPanel
            submitting={submitting}
            notes={notes}
            onNotes={setNotes}
            qcChecked={qcChecked}
            onApprove={handleQualityApproved}
            onReject={handleQualityRejected}
          />
        );

      case STATUS.QUALITY_APPROVED:
        return (
          <DispatchPanel
            transferTo={deliveryDestinationName(req)}
            submitting={submitting}
            notes={notes}
            onNotes={setNotes}
            dispatchNumber={dispatchNumber}
            onDispatch={setDispatchNumber}
            onAction={handleDispatched}
          />
        );

      case STATUS.DISPATCHED_TO_SITE:
        return (
          <SiteReceptionPanel
            req={req}
            items={items}
            submitting={submitting}
            notes={notes}
            onNotes={setNotes}
            onAction={handleSiteReceived}
          />
        );

      case STATUS.DELIVERED:
      case STATUS.WAREHOUSE_UPDATED:
        return <DeliveredPanel navigate={navigate} />;

      case STATUS.QUALITY_REJECTED:
        return <QualityRejectedPanel navigate={navigate} />;

      default:
        return (
          <div className="bg-gray-50 border border-gray-200 rounded-xl p-6 text-center">
            <p className="text-sm text-gray-500">
              No hay acciones disponibles para el estado actual de este requerimiento.
            </p>
            <button
              onClick={() => navigate('/rq/warehouse')}
              className="mt-4 text-sm text-blue-600 dark:text-blue-400 hover:underline"
            >
              Volver al Panel de Almacén
            </button>
          </div>
        );
    }
  }

  return (
    <>
    <div className="max-w-6xl mx-auto space-y-5">
      {/* Back */}
      <button
        onClick={() => navigate('/rq/warehouse')}
        className="inline-flex items-center gap-1.5 text-sm text-gray-500 hover:text-gray-700 transition-colors"
      >
        <ArrowLeft size={16} />
        Panel de Almacén
      </button>

      {/* Error banner */}
      {error && (
        <div className="flex items-start gap-3 p-4 bg-red-50 dark:bg-red-500/10 border border-red-300 dark:border-red-500/30 rounded-xl">
          <AlertCircle size={18} className="text-red-500 shrink-0 mt-0.5" />
          <div className="min-w-0">
            <p className="text-sm font-semibold text-red-700 dark:text-red-300">Error al procesar la acción</p>
            <p className="text-sm text-red-600 dark:text-red-400 mt-0.5">{error}</p>
          </div>
          <button
            onClick={() => setError(null)}
            className="shrink-0 text-red-400 hover:text-red-600 dark:hover:text-red-400"
          >
            <XCircle size={18} />
          </button>
        </div>
      )}

      {/* Page title */}
      <div className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-3">
        <div>
          <h1 className="text-3xl font-extrabold text-gray-900 flex items-center gap-2">
            <Warehouse size={26} className="text-teal-600 dark:text-teal-400" />
            Gestión de Almacén
          </h1>
          <p className="text-sm text-gray-500 mt-0.5">
            <span className="font-mono font-semibold text-teal-700 dark:text-teal-300">{rqNumber}</span>
            {' '}— {req.description}
          </p>
        </div>
        <div className="flex items-center gap-2 shrink-0">
          <PriorityBadge priority={req.priority} />
          <StatusBadge status={reqStatus} />
        </div>
      </div>

      {/* Progress bar */}
      <WarehouseProgressBar currentStatus={reqStatus} />

      {/* Two-column layout */}
      <div className="grid grid-cols-1 lg:grid-cols-5 gap-5">
        {/* LEFT: RQ details + items */}
        <div className="lg:col-span-3 space-y-5">
          {/* Info card */}
          <div className="bg-white rounded-xl border border-gray-200 shadow-sm p-6">
            <h2 className="text-base font-semibold text-gray-800 mb-4">
              Información del Requerimiento
            </h2>
            <InfoRow
              icon={Building2}
              label="Proyecto"
              value={(req.project_code ?? req.projectCode) ? `${req.project_code ?? req.projectCode} — ${req.project_name ?? req.projectName}` : req.flow === 'ADMINISTRATIVE' ? 'Oficina Central' : '—'}
            />
            <InfoRow
              icon={User}
              label="Solicitante"
              value={req.requested_by_name ?? req.requestedByName}
            />
            <InfoRow
              icon={Calendar}
              label="Fecha Requerida"
              value={formatDate(req.fecha_necesidad ?? req.required_date ?? req.requiredDate)}
            />
            {(req.work_location ?? req.workLocation) && (
              <InfoRow
                icon={MapPin}
                label="Ubicacion en Obra"
                value={req.work_location ?? req.workLocation}
              />
            )}
            {(req.estimated_cost ?? req.estimatedCost) && (
              <InfoRow
                icon={Package}
                label="Costo Estimado"
                value={formatCurrency(req.estimated_cost ?? req.estimatedCost)}
              />
            )}
            {req.justification && (
              <div className="mt-4 pt-4 border-t border-gray-100">
                <p className="text-xs font-semibold text-gray-400 uppercase tracking-wide mb-2">
                  Justificacion
                </p>
                <p className="text-sm text-gray-700 leading-relaxed">{req.justification}</p>
              </div>
            )}
          </div>

          {/* Items table */}
          <ItemsTable
            items={items}
            qcChecked={qcChecked}
            onQcToggle={handleQcToggle}
            showQC={showQC}
          />

        </div>

        {/* RIGHT: Action panel */}
        <div className="lg:col-span-2">
          {renderActionPanel()}
        </div>
      </div>

      {/* Historial section - full width */}
      {approvals.length > 0 && (
        <div className="bg-white rounded-xl border border-gray-200 shadow-sm p-6">
          <h2 className="text-base font-semibold text-gray-800 mb-4">Historial del Requerimiento</h2>
          <ApprovalChain approvals={approvals} />
        </div>
      )}
    </div>

    {/* Confirm modal */}
    {confirmModal && (
      <ConfirmModal
        isOpen
        title={confirmModal.title}
        message={confirmModal.message}
        confirmText={confirmModal.confirmText}
        confirmColor={confirmModal.confirmColor}
        icon={confirmModal.icon}
        onConfirm={() => { setConfirmModal(null); confirmModal.onConfirm(); }}
        onCancel={() => setConfirmModal(null)}
      />
    )}
    </>
  );
}
