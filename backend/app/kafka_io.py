import json, os
from confluent_kafka import Producer


def kafka_config(**extra) -> dict:
    """Client settings shared by the producer and the worker.

    Plain local Kafka needs only KAFKA_BOOTSTRAP. A secured cluster (e.g.
    Strimzi with SCRAM-SHA-512) also sets KAFKA_SECURITY_PROTOCOL
    (SASL_PLAINTEXT or SASL_SSL), KAFKA_SASL_MECHANISM, KAFKA_SASL_USERNAME,
    KAFKA_SASL_PASSWORD and, for TLS, KAFKA_SSL_CA_LOCATION.
    """
    config = {"bootstrap.servers": os.getenv("KAFKA_BOOTSTRAP", "kafka:9092")}
    optional = {
        "security.protocol": "KAFKA_SECURITY_PROTOCOL",
        "sasl.mechanism": "KAFKA_SASL_MECHANISM",
        "sasl.username": "KAFKA_SASL_USERNAME",
        "sasl.password": "KAFKA_SASL_PASSWORD",
        "ssl.ca.location": "KAFKA_SSL_CA_LOCATION",
    }
    for key, env in optional.items():
        if os.getenv(env):
            config[key] = os.environ[env]
    config.update(extra)
    return config


def publish_import(job_id: str, user_id: int, notes: list[dict]) -> None:
    producer = Producer(kafka_config())
    payload = json.dumps({"job_id": job_id, "user_id": user_id, "notes": notes})
    producer.produce("noteflow.imports", key=job_id, value=payload)
    producer.flush(10)
