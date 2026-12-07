"""
Selector de base de datos.

  DB_BACKEND=firestore  → Firebase Firestore (por defecto si hay FIREBASE_CREDENTIALS)
  DB_BACKEND=sqlite     → archivo local datos/ciudad.db (respaldo si no hay internet en el túnel)
"""
from .config import settings

if settings.db_backend == "firestore":
    from . import db_firestore as _impl
else:
    from . import db_sqlite as _impl

BACKEND = settings.db_backend

init = _impl.init
now = _impl.now
insert_agent = _impl.insert_agent
get_agent = _impl.get_agent
agent_by_badge = _impl.agent_by_badge
recent_agents = _impl.recent_agents
count_by_team = _impl.count_by_team
set_role = _impl.set_role
set_blocks_many = _impl.set_blocks_many
consented_contacts = _impl.consented_contacts
insert_task = _impl.insert_task
recent_tasks = _impl.recent_tasks
log_energy = _impl.log_energy
log = _impl.log
logbook = _impl.logbook
set_kv = _impl.set_kv
get_kv = _impl.get_kv
