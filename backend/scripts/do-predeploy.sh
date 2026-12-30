#!/bin/sh
# SYSPCC-024: job PRE_DEPLOY de App Platform. Migra el esquema y carga los
# datos de referencia (AcquisitionTypeConfig, WorkflowStep). seed_data es
# idempotente (get_or_create) y no crea usuarios. NUNCA seed_demo aqui:
# seed_guard lo bloquea en produccion.
set -e

python manage.py migrate --noinput
python manage.py seed_data
# SYSPCC-043: asigna almacen a las filas que los pods anteriores escribieron sin el.
# Idempotente. Conviene repetirlo a mano tras el cambio de pods.
python manage.py sync_warehouse_fk
