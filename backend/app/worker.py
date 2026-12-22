import json, os, pathlib
from confluent_kafka import Consumer
from sqlalchemy import select
from .database import SessionLocal, Base, engine
from .models import Note, ImportJob
from .cache import sync_import_job, invalidate_analytics_cache
from . import analytics_store
from .kafka_io import kafka_config

# Touched on every poll loop; the Kubernetes liveness probe checks its age
# so a hung consumer gets restarted.
HEARTBEAT = pathlib.Path(os.getenv("WORKER_HEARTBEAT_FILE", "/tmp/worker-heartbeat"))

def main():
    Base.metadata.create_all(bind=engine)
    consumer=Consumer(kafka_config(**{"group.id":"noteflow-import-workers",
        "auto.offset.reset":"earliest","enable.auto.commit":False}))
    consumer.subscribe(["noteflow.imports"])
    try:
        while True:
            msg=consumer.poll(1.0)
            HEARTBEAT.touch()
            if msg is None: continue
            if msg.error(): print(msg.error()); continue
            event=json.loads(msg.value())
            db=SessionLocal()
            try:
                job=db.get(ImportJob,event["job_id"])
                if job and job.status!="completed":
                    job.status="processing"
                    sync_import_job(job)
                    notes=event["notes"]
                    analytics_rows=[]
                    for start in range(0,len(notes),100):
                        batch=[Note(user_id=event["user_id"],title=n["title"],content=n["content"]) for n in notes[start:start+100]]
                        db.add_all(batch); db.flush()
                        # Snapshot before commit expires the objects (avoids a reload per note).
                        analytics_rows.extend(analytics_store.rows_for(batch))
                        job.processed += len(batch)
                        sync_import_job(job)
                    job.status="completed"; db.commit()
                    # Mirror into ClickHouse only after Postgres has committed.
                    for start in range(0,len(analytics_rows),5000):
                        analytics_store.insert_rows(analytics_rows[start:start+5000])
                    sync_import_job(job)
                    invalidate_analytics_cache(event["user_id"])
                consumer.commit(message=msg)
            except Exception as exc:
                db.rollback(); print("Import processing failed:",exc)
            finally: db.close()
    finally: consumer.close()

if __name__=="__main__": main()
