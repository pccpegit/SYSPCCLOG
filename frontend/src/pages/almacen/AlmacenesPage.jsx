import { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { Building2, CheckCircle, Loader2, Pencil, Plus, Power, XCircle } from 'lucide-react';
import {
  createWarehouse, getAvailableProjects, getWarehouses, updateWarehouse,
} from '../../api/almacen';
import { useAuth } from '../../context/useAuth';
import { useToast } from '../../context/useToast';
import { useActiveWarehouse, useWarehouseErrors } from '../../context/useActiveWarehouse';
import useFocusFirstInvalid from '../../hooks/useFocusFirstInvalid';
import HRDialog from '../../components/rrhh/HRDialog';
import ConfirmModal from '../../components/ui/ConfirmModal';
import {
  Banner, Card, Chip, EmptyBlock, ErrorBlock, Field, LoadingBlock, PageHeader, Pagination,
} from '../../components/almacen/ui';
import { btnPrimary, btnSecondary, inputCls, thCls } from '../../components/almacen/uiStyles';
import { extractFieldErrors } from '../../utils/apiErrors';
import { formatQty } from '../../utils/almacen';
import { warehouseErrorCode } from '../../utils/warehouseErrors';

const PAGE_SIZE = 25; // WarehousePagination del servidor
const KIND_LABELS = { CENTRAL: 'Central', PROJECT: 'Obra', OFFICE: 'Oficina', LEGACY: 'Histórico' };
const projectText = (project) => (project ? `${project.code} — ${project.name}` : '—');
const textOf = (value) => (typeof value === 'string' ? value : '');

/** Alta de un almacén de obra: proyecto sin almacén + nombre opcional. */
function CreateDialog({ onClose, onCreated, onStale }) {
  const { describe } = useWarehouseErrors();
  const [projects, setProjects] = useState({ status: 'loading', rows: [] });
  const [project, setProject] = useState('');
  const [name, setName] = useState('');
  const [errors, setErrors] = useState({});
  const [formError, setFormError] = useState('');
  const [saving, setSaving] = useState(false);
  const inFlight = useRef(false);
  const projectRef = useRef(null);
  const { formRef, focusFirstInvalid } = useFocusFirstInvalid();

  const loadProjects = useCallback(async () => {
    try {
      const { data } = await getAvailableProjects();
      setProjects({ status: 'ready', rows: Array.isArray(data) ? data : [] });
    } catch {
      setProjects({ status: 'error', rows: [] });
    }
  }, []);

  useEffect(() => {
    const timer = setTimeout(loadProjects, 0);
    return () => clearTimeout(timer);
  }, [loadProjects]);

  // El diálogo abre con la lista aún cargando: el foco va al campo cuando aparece.
  useEffect(() => {
    if (projects.status === 'ready') projectRef.current?.focus();
  }, [projects.status]);

  const submit = async (event) => {
    event.preventDefault();
    if (inFlight.current) return;
    setFormError('');
    if (!project) {
      setErrors({ project: 'Elija el proyecto.' });
      focusFirstInvalid();
      return;
    }
    setErrors({});
    inFlight.current = true;
    setSaving(true);
    try {
      const { data } = await createWarehouse({ project: Number(project), ...(name.trim() ? { name: name.trim() } : {}) });
      onCreated(data);
    } catch (err) {
      const fields = extractFieldErrors(err);
      setErrors({ project: textOf(fields.project), name: textOf(fields.name) });
      if (fields.project || fields.name) focusFirstInvalid();
      if (!fields.project && !fields.name) setFormError(describe(err, 'No se pudo crear el almacén. Intente nuevamente.'));
      if (warehouseErrorCode(err) === 'WAREHOUSE_PROJECT_EXISTS') {
        setProject('');
        loadProjects();
        onStale();
      }
    } finally {
      inFlight.current = false;
      setSaving(false);
    }
  };

  return (
    <HRDialog open title="Crear almacén de obra" description="Cada proyecto puede tener un almacén de obra." onClose={onClose} busy={saving}>
      {/* Fuera del formulario: debe seguir a la vista si ya no quedan proyectos. */}
      {formError && <Banner tone="red" live="assertive" className="mb-4">{formError}</Banner>}
      {projects.status === 'loading' && <LoadingBlock label="Cargando proyectos…" className="h-24" />}
      {projects.status === 'error' && <ErrorBlock message="No se pudieron cargar los proyectos." onRetry={loadProjects} />}
      {projects.status === 'ready' && projects.rows.length === 0 && (
        <p className="text-sm text-gray-600">Todos los proyectos activos ya tienen su almacén.</p>
      )}
      {projects.status === 'ready' && projects.rows.length > 0 && (
        <form ref={formRef} onSubmit={submit} noValidate className="space-y-4">
          <Field label="Proyecto" required error={errors.project}>
            <select ref={projectRef} value={project} onChange={(e) => setProject(e.target.value)} className={inputCls(!!errors.project)}>
              <option value="">Seleccione…</option>
              {projects.rows.map((p) => <option key={p.id} value={p.id}>{projectText(p)}</option>)}
            </select>
          </Field>
          <Field label="Nombre del almacén" error={errors.name} hint="Si lo deja vacío se llamará «Almacén de Obra – nombre del proyecto».">
            <input value={name} onChange={(e) => setName(e.target.value)} className={inputCls(!!errors.name)} />
          </Field>
          <div className="flex flex-col-reverse sm:flex-row gap-3">
            <button type="button" onClick={onClose} disabled={saving} className={`${btnSecondary} flex-1`}>Cancelar</button>
            <button type="submit" aria-disabled={saving} className={`${btnPrimary} flex-1`}>
              {saving && <Loader2 size={16} className="animate-spin" aria-hidden="true" />}
              {saving ? 'Creando…' : 'Crear almacén'}
            </button>
          </div>
        </form>
      )}
    </HRDialog>
  );
}

function RenameDialog({ warehouse, onClose, onSaved }) {
  const { describe } = useWarehouseErrors();
  const [name, setName] = useState(warehouse.name);
  const [error, setError] = useState('');
  const [saving, setSaving] = useState(false);
  const inFlight = useRef(false);
  const inputRef = useRef(null);
  const { formRef, focusFirstInvalid } = useFocusFirstInvalid();

  const submit = async (event) => {
    event.preventDefault();
    if (inFlight.current) return;
    if (!name.trim()) {
      setError('Escriba el nombre.');
      focusFirstInvalid();
      return;
    }
    inFlight.current = true;
    setSaving(true);
    setError('');
    try {
      const { data } = await updateWarehouse(warehouse.id, { name: name.trim() });
      onSaved(data);
    } catch (err) {
      setError(textOf(extractFieldErrors(err).name) || describe(err, 'No se pudo guardar el nombre. Intente nuevamente.'));
      focusFirstInvalid();
    } finally {
      inFlight.current = false;
      setSaving(false);
    }
  };

  return (
    <HRDialog open title="Renombrar almacén" onClose={onClose} busy={saving} initialFocusRef={inputRef}>
      <form ref={formRef} onSubmit={submit} noValidate className="space-y-4">
        <Field label="Nombre del almacén" required error={error}>
          <input ref={inputRef} value={name} onChange={(e) => setName(e.target.value)} className={inputCls(!!error)} />
        </Field>
        <div className="flex flex-col-reverse sm:flex-row gap-3">
          <button type="button" onClick={onClose} disabled={saving} className={`${btnSecondary} flex-1`}>Cancelar</button>
          <button type="submit" aria-disabled={saving} className={`${btnPrimary} flex-1`}>
            {saving ? 'Guardando…' : 'Guardar'}
          </button>
        </div>
      </form>
    </HRDialog>
  );
}

/** Administración de almacenes (SYSPCC-045, solo Jefe Logístico; el servidor lo valida). */
export default function AlmacenesPage() {
  const { isSuperUser } = useAuth();
  const { showToast } = useToast();
  const { reload: reloadScope } = useActiveWarehouse();
  const { describe, check } = useWarehouseErrors();
  const [list, setList] = useState({ status: 'loading', rows: [], total: 0 });
  const [page, setPage] = useState(1);
  const [creating, setCreating] = useState(false);
  const [renaming, setRenaming] = useState(null);
  const [toggling, setToggling] = useState(null);
  const [actionError, setActionError] = useState('');
  const inFlight = useRef(false);
  const seq = useRef(0);

  const load = useCallback(async () => {
    const mine = ++seq.current;
    setList((prev) => ({ ...prev, status: prev.rows.length ? 'ready' : 'loading' }));
    try {
      const { data } = await getWarehouses({ page });
      if (mine !== seq.current) return;
      const rows = data?.results ?? [];
      setList({ status: 'ready', rows, total: data?.count ?? rows.length });
    } catch (err) {
      check(err);
      if (mine === seq.current) setList({ status: 'error', rows: [], total: 0 });
    }
  }, [page, check]);

  useEffect(() => {
    const timer = setTimeout(load, 0);
    return () => clearTimeout(timer);
  }, [load]);

  const refresh = () => { load(); reloadScope(); };
  const saved = (message) => {
    setActionError('');
    showToast({ type: 'success', message });
    refresh();
  };

  const toggle = async () => {
    const target = toggling;
    setToggling(null);
    if (!target || inFlight.current) return;
    inFlight.current = true;
    setActionError('');
    try {
      await updateWarehouse(target.id, { is_active: !target.is_active });
      saved(target.is_active ? `«${target.name}» quedó desactivado.` : `«${target.name}» quedó activo.`);
    } catch (err) {
      setActionError(`${target.name}: ${describe(err, 'No se pudo cambiar el estado. Intente nuevamente.')}`);
    } finally {
      inFlight.current = false;
    }
  };

  return (
    <div className="space-y-5 max-w-6xl mx-auto">
      <PageHeader
        title="Almacenes"
        subtitle="El Almacén Central y los almacenes de obra de cada proyecto."
        icon={Building2}
        actions={(
          <button type="button" onClick={() => setCreating(true)} className={`${btnPrimary} w-full sm:w-auto`}>
            <Plus size={16} aria-hidden="true" /> Crear almacén
          </button>
        )}
      />

      <Banner tone="blue">
        Cada almacenero de obra ve el almacén de obra del proyecto que tiene asignado en su usuario. El
        administrador del sistema asigna el proyecto al usuario y el Jefe de Logística crea el almacén del proyecto.
        {isSuperUser && (
          <>{' '}<Link to="/sistema" className="font-semibold underline">Asignar usuarios a proyectos</Link></>
        )}
      </Banner>

      {actionError && <Banner tone="red" live="assertive">{actionError}</Banner>}

      <Card className="overflow-hidden">
        {list.status === 'loading' ? (
          <LoadingBlock label="Cargando almacenes…" />
        ) : list.status === 'error' ? (
          <ErrorBlock message="No se pudieron cargar los almacenes." onRetry={load} />
        ) : list.rows.length === 0 ? (
          <EmptyBlock icon={Building2} title="Todavía no hay almacenes." hint="Use «Crear almacén»." />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <caption className="sr-only">Almacenes</caption>
              <thead>
                <tr className="bg-gray-50 border-b border-gray-100 text-left">
                  <th scope="col" className={thCls}>Nombre</th>
                  <th scope="col" className={thCls}>Tipo</th>
                  <th scope="col" className={`${thCls} hidden md:table-cell`}>Proyecto</th>
                  <th scope="col" className={`${thCls} text-right`}>Ítems con stock</th>
                  <th scope="col" className={thCls}>Estado</th>
                  <th scope="col" className={thCls}>Acciones</th>
                </tr>
              </thead>
              <tbody className="divide-y divide-gray-100">
                {list.rows.map((w) => (
                  <tr key={w.id} className="hover:bg-gray-50">
                    <th scope="row" className="px-4 py-3 text-left font-medium text-gray-900">
                      {w.name}
                      {w.project && <span className="block md:hidden text-xs font-normal text-gray-500">{projectText(w.project)}</span>}
                    </th>
                    <td className="px-4 py-3 text-gray-600">{KIND_LABELS[w.kind] ?? w.kind}</td>
                    <td className="px-4 py-3 text-gray-600 hidden md:table-cell">{projectText(w.project)}</td>
                    <td className="px-4 py-3 text-right tabular-nums">{formatQty(w.items_with_stock)}</td>
                    <td className="px-4 py-3">
                      {w.is_active
                        ? <Chip tone="emerald" icon={CheckCircle}>Activo</Chip>
                        : <Chip tone="gray" icon={XCircle}>Desactivado</Chip>}
                    </td>
                    <td className="px-4 py-3">
                      <div className="flex flex-wrap gap-2">
                        <button type="button" onClick={() => setRenaming(w)} aria-label={`Renombrar ${w.name}`} className={btnSecondary}>
                          <Pencil size={14} aria-hidden="true" /> Renombrar
                        </button>
                        {w.kind !== 'CENTRAL' && (
                          <button
                            type="button"
                            onClick={() => setToggling(w)}
                            aria-label={`${w.is_active ? 'Desactivar' : 'Activar'} ${w.name}`}
                            className={btnSecondary}
                          >
                            <Power size={14} aria-hidden="true" /> {w.is_active ? 'Desactivar' : 'Activar'}
                          </button>
                        )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {list.status === 'ready' && list.total > PAGE_SIZE && (
          <Pagination page={page} pageSize={PAGE_SIZE} total={list.total} noun="almacenes" onPage={setPage} />
        )}
      </Card>

      {creating && (
        <CreateDialog
          onClose={() => setCreating(false)}
          onStale={refresh}
          onCreated={(created) => { setCreating(false); saved(`Se creó «${created?.name ?? 'el almacén'}».`); }}
        />
      )}
      {renaming && (
        <RenameDialog
          warehouse={renaming}
          onClose={() => setRenaming(null)}
          onSaved={() => { setRenaming(null); saved('Nombre guardado.'); }}
        />
      )}
      <ConfirmModal
        isOpen={Boolean(toggling)}
        title={toggling?.is_active ? '¿Desactivar el almacén?' : '¿Activar el almacén?'}
        message={toggling?.is_active
          ? `En «${toggling?.name}» no se podrán registrar ingresos ni egresos. Solo se puede desactivar si no tiene stock.`
          : `En «${toggling?.name}» se podrá volver a registrar.`}
        confirmText={toggling?.is_active ? 'Desactivar' : 'Activar'}
        confirmColor={toggling?.is_active ? 'bg-rose-600 hover:bg-rose-700' : 'bg-emerald-700 hover:bg-emerald-800'}
        onCancel={() => setToggling(null)}
        onConfirm={toggle}
      />
    </div>
  );
}
