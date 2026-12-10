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
set_agent_obra = _impl.set_agent_obra
create_obra = _impl.create_obra
get_obra = _impl.get_obra
update_obra = _impl.update_obra
add_obra_member = _impl.add_obra_member
remove_obra_member = _impl.remove_obra_member
set_blocks_many = _impl.set_blocks_many
update_agents_many = _impl.update_agents_many
agents_by_device = _impl.agents_by_device
consented_contacts = _impl.consented_contacts
insert_task = _impl.insert_task
recent_tasks = _impl.recent_tasks
log_energy = _impl.log_energy
log = _impl.log
logbook = _impl.logbook
set_kv = _impl.set_kv
get_kv = _impl.get_kv
