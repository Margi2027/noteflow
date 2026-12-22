NoteFlow on Kubernetes - Complete Guide
=======================================

Production-style deployment of NoteFlow on a local kind cluster, using the
manifests in k8s/ and plain kubectl.

| Item           | Value                                                             |
|----------------|-------------------------------------------------------------------|
| Cluster        | kind cluster "k8" (context kind-k8), 1 node                       |
| Namespace      | noteflow                                                          |
| Manifests      | k8s/ (one folder per service)                                     |
| App URL        | https://noteflow.localhost (Caddy ingress, TLS)                   |
| Kafka          | Strimzi 1.4.0 operator, 3 nodes (each controller + broker), KRaft |
| Ingress        | Caddy ingress controller, namespace caddy-system                  |
| Security       | Restricted Pod Security, NetworkPolicies, non-root containers     |
| Resources      | About 8 GB free RAM, 4+ CPU cores, 100 GB disk                    |
| Quick commands | k8s.md (data stores + backend, copy-paste steps)                  |


Contents
--------

     1. Architecture
     2. Deployment Roadmap
     3. Step 0  - Prepare Your Machine
     4. Step 1  - The kind Cluster
     5. Step 2  - metrics-server
     6. Step 3  - Build and Load Images
     7. Step 4  - Namespace, Config and Secrets
     8. Step 5  - PostgreSQL, Redis, ClickHouse
     9. Step 6  - Backend
    10. Step 7  - Kafka (Strimzi)
    11. Step 8  - Worker
    12. Step 9  - Frontend, Ingress and HTTPS
    13. Step 10 - Verify Production Behaviour
    14. Optional - Import Your Docker Compose Data
    15. Day-2 Operations
    16. Best Practices Applied
    17. Troubleshooting
    18. Clean Up
    19. Moving to a Real Cluster


1. Architecture
---------------

                      Browser  ->  https://noteflow.localhost
                                        |
                                        v
    +=============================== kind cluster "k8" ================================+
    |                                                                                  |
    |   caddy-system           strimzi                    kube-system                  |
    |   +----------------+     +---------------------+    +----------------+           |
    |   | Caddy ingress  |     | Strimzi operator    |    | metrics-server |           |
    |   | TLS :443       |     | runs Kafka for us   |    | feeds the HPAs |           |
    |   +-------+--------+     +----------+----------+    +----------------+           |
    |           |                         |                                            |
    |   - - - - | - - - - - - - - - - - - | - - - - - - - - namespace noteflow - - - -  |
    |           |                         |                                            |
    |     /api /health /docs     /        |                                            |
    |           |                |        v                                            |
    |           v                v     +------------------------------+                |
    |     +-----------+   +----------+ | Kafka: noteflow-dual-role-0  |                |
    |     | backend   |   | frontend | |        noteflow-dual-role-1  |                |
    |     | 2-6 pods  |   | 2-4 pods | |        noteflow-dual-role-2  |                |
    |     +-----+-----+   +----------+ +--------------+---------------+                |
    |           |                                     |                                |
    |           |   +---------------------------------+  produce / consume             |
    |           |   |                                 v                                |
    |           |   |                          +-------------+                         |
    |           |   |                          | worker (x2) |                         |
    |           |   |                          +------+------+                         |
    |           v   v                                 v                                |
    |     +------------+   +----------+   +--------------+                             |
    |     | postgres-0 |   | redis-0  |   | clickhouse-0 |   <- used by backend+worker |
    |     | 20Gi PVC   |   | 5Gi PVC  |   | 20Gi PVC     |                             |
    |     +------------+   +----------+   +--------------+                             |
    |           ^                                                                      |
    |           +-- postgres-backup CronJob (nightly, 02:30 UTC)                       |
    +==================================================================================+

Request routing (k8s/frontend/ingress.yaml):

| Path                 | Goes to          | Port |
|----------------------|------------------|------|
| /api/...             | backend Service  | 8000 |
| /health              | backend Service  | 8000 |
| /docs, /openapi.json | backend Service  | 8000 |
| / (everything else)  | frontend Service | 80   |

Without the Ingress, the frontend's nginx also proxies /api, /health and
/docs to the backend. So "kubectl port-forward svc/frontend" works on its own.

What runs where:

| Namespace          | Contents                                      | Installed by  |
|--------------------|-----------------------------------------------|---------------|
| noteflow           | All application pods, Services, PVCs, Ingress | kubectl apply |
| strimzi            | Strimzi cluster operator                      | Helm          |
| caddy-system       | Caddy ingress controller                      | Helm          |
| kube-system        | metrics-server (plus Kubernetes system pods)  | Helm          |
| local-path-storage | kind's storage provisioner (creates the PVs)  | kind          |


2. Deployment Roadmap
---------------------

| Step | What you do                        | Depends on | Time    |
|------|------------------------------------|------------|---------|
| 0    | Prepare your machine               | -          | 5 min   |
| 1    | Create or check the kind cluster   | 0          | 2 min   |
| 2    | Install metrics-server             | 1          | 2 min   |
| 3    | Build and load the app images      | 1          | 3 min   |
| 4    | Namespace, config and secrets      | 1          | 1 min   |
| 5    | PostgreSQL, Redis, ClickHouse      | 4          | 3 min   |
| 6    | Backend                            | 3, 5       | 2 min   |
| 7    | Kafka (Strimzi operator + cluster) | 4          | 5-8 min |
| 8    | Worker                             | 6, 7       | 1 min   |
| 9    | Frontend, Ingress and HTTPS        | 3, 6       | 3 min   |
| 10   | Verify production behaviour        | all        | 10 min  |

Why this order:

    config + secrets
         |
         v
    postgres --> redis --> clickhouse
         |
         v
    backend  (init container waits for postgres:5432)
         |
         v
    Strimzi --> Kafka --> topic + user (creates Secret noteflow-app)
         |
         v
    worker   (init container waits for backend /health)
         |
         v
    frontend + Caddy ingress


3. Step 0 - Prepare Your Machine
--------------------------------

Tools:

| Tool    | Version                                | Check                    |
|---------|----------------------------------------|--------------------------|
| Docker  | 24+                                    | docker version           |
| kind    | 0.24 or newer (enforces NetworkPolicy) | kind version             |
| kubectl | within 1 minor version of cluster      | kubectl version --client |
| Helm    | 3.x                                    | helm version             |
| openssl | any                                    | openssl version          |

Check free memory (available should be 8 GB or more):

    free -h

If memory is low, stop the Docker Compose stack (no data is deleted):

    docker compose stop

Raise the inotify limits. With the default limits, kind clusters fail with
"too many open files": kube-proxy and the storage provisioner crash-loop.

    sudo sysctl fs.inotify.max_user_instances=512
    sudo sysctl fs.inotify.max_user_watches=524288
    echo -e "fs.inotify.max_user_instances=512\nfs.inotify.max_user_watches=524288" | sudo tee /etc/sysctl.d/99-kind-inotify.conf

Always check the context before kubectl or helm commands:

    kubectl config current-context        # must print: kind-k8


4. Step 1 - The kind Cluster
----------------------------

The cluster config is in kind-cluster.yaml (project root). It creates one
node with ports 80 and 443 of this machine mapped into the cluster, so the
Caddy ingress is reachable at https://noteflow.localhost with no
port-forward running.

    kind: Cluster
    apiVersion: kind.x-k8s.io/v1alpha4
    name: k8
    nodes:
      - role: control-plane
        labels:
          ingress-ready: "true"          # Caddy runs on this node
        extraPortMappings:
          - containerPort: 80
            hostPort: 80
            listenAddress: "127.0.0.1"   # reachable only from this machine
          - containerPort: 443
            hostPort: 443
            listenAddress: "127.0.0.1"

The file is kept outside k8s/ on purpose, so "kubectl apply -f k8s/ -R"
never tries to apply it.

Check that ports 80 and 443 are free, then create the cluster:

    ss -ltn | grep -E ':(80|443)\s' || echo "80 and 443 are free"
    kind create cluster --config kind-cluster.yaml --wait 120s

Verify:

    kubectl get nodes -o wide             # k8-control-plane  Ready
    kubectl get storageclass              # standard (default)
    docker port k8-control-plane          # 80 and 443 -> 127.0.0.1

Note: port mappings can only be set when a cluster is created. To add them
to an existing cluster you must delete it ("kind delete cluster --name k8")
and create it again. Everything inside it is lost.


5. Step 2 - metrics-server
--------------------------

The HPAs need CPU and memory numbers. Without metrics-server they show
"<unknown>" and never scale.

    helm repo add metrics-server https://kubernetes-sigs.github.io/metrics-server/
    helm repo update
    helm install metrics-server metrics-server/metrics-server -n kube-system --set args={--kubelet-insecure-tls}

    kubectl -n kube-system rollout status deploy/metrics-server
    kubectl top nodes                      # numbers appear after about 1 minute

Note: --kubelet-insecure-tls is only for kind (self-signed kubelet
certificates). Never use it on a real cluster.


6. Step 3 - Build and Load Images
---------------------------------

Use immutable tags (1.0.0, 1.0.1, ...), never "latest". The manifests use
1.0.0. A new tag is what triggers a rolling update.

    docker build -t noteflow-backend:1.0.0  backend
    docker build -t noteflow-frontend:1.0.0 frontend

    kind load docker-image noteflow-backend:1.0.0  --name k8
    kind load docker-image noteflow-frontend:1.0.0 --name k8

Verify:

    docker exec k8-control-plane crictl images | grep noteflow

| Image                                       | How it reaches the node       |
|---------------------------------------------|-------------------------------|
| noteflow-backend, noteflow-frontend         | kind load (built locally)     |
| postgres, redis, clickhouse, busybox, Kafka | Pulled from public registries |

The worker uses the same noteflow-backend image.


7. Step 4 - Namespace, Config and Secrets
-----------------------------------------

    kubectl apply -f k8s/namespace.yaml
    kubectl apply -f k8s/configmap.yaml
    kubectl apply -f k8s/network-policies.yaml
    kubectl apply -f k8s/secrets.yaml

namespace.yaml also creates a LimitRange (default container resources) and a
ResourceQuota (8 CPU, 16Gi memory, 200Gi storage).

Secret keys (k8s/secrets.yaml, template in k8s/secrets.yaml.example):

| Key                 | Used by                           | Generate with                 |
|---------------------|-----------------------------------|-------------------------------|
| POSTGRES_PASSWORD   | postgres, backend, worker, backup | openssl rand -hex 24          |
| REDIS_PASSWORD      | redis, backend, worker            | openssl rand -hex 24          |
| CLICKHOUSE_PASSWORD | clickhouse, backend, worker       | openssl rand -hex 24          |
| JWT_SECRET          | backend                           | openssl rand -hex 32          |
| ADMIN_PASSWORD      | first admin login                 | you choose                    |
| Kafka password      | backend, worker                   | Strimzi (Secret noteflow-app) |

Hex values are safe inside connection URLs. Never commit k8s/secrets.yaml.

Verify:

    kubectl -n noteflow get cm noteflow-config secret noteflow-secrets


8. Step 5 - PostgreSQL, Redis, ClickHouse
-----------------------------------------

    kubectl apply -f k8s/postgres/
    kubectl -n noteflow rollout status statefulset/postgres --timeout=5m

    kubectl apply -f k8s/redis/
    kubectl -n noteflow rollout status statefulset/redis --timeout=3m

    kubectl apply -f k8s/clickhouse/
    kubectl -n noteflow rollout status statefulset/clickhouse --timeout=5m

Verify:

    kubectl -n noteflow get pvc
    kubectl -n noteflow exec postgres-0 -- psql -U noteflow -d noteflow -c 'select version();'
    kubectl -n noteflow exec redis-0 -- sh -c 'redis-cli -a "$REDIS_PASSWORD" --no-auth-warning ping'
    kubectl -n noteflow exec clickhouse-0 -- sh -c 'clickhouse-client --user "$CLICKHOUSE_USER" --password "$CLICKHOUSE_PASSWORD" -q "SHOW DATABASES"'

| Store      | Pod          | PVC               | Size | Client Service  |
|------------|--------------|-------------------|------|-----------------|
| PostgreSQL | postgres-0   | data-postgres-0   | 20Gi | postgres:5432   |
| Redis      | redis-0      | data-redis-0      | 5Gi  | redis:6379      |
| ClickHouse | clickhouse-0 | data-clickhouse-0 | 20Gi | clickhouse:8123 |
| Backups    | (CronJob)    | postgres-backups  | 20Gi | -               |

postgres-backups stays Pending until the first backup job runs. This is
normal: kind's storage binds a volume only when a pod uses it.


9. Step 6 - Backend
-------------------

The backend reads the Kafka password from the Secret noteflow-app. Strimzi
creates it in Step 7. Until then, a placeholder lets the backend start
(it works without Kafka; only imports fail):

    kubectl -n noteflow create secret generic noteflow-app --from-literal=password=placeholder

Deploy:

    kubectl apply -f k8s/backend/
    kubectl -n noteflow rollout status deployment/backend --timeout=6m

Verify:

    kubectl -n noteflow logs deploy/backend --tail=50
    kubectl -n noteflow port-forward svc/backend 8000:8000 &
    curl -s localhost:8000/health; echo
    kill %1

On startup the backend creates the tables and the admin user, then copies
all notes into ClickHouse. With 2 replicas, a Postgres advisory lock makes
the second one wait for the first. This is normal.


10. Step 7 - Kafka (Strimzi)
----------------------------

7a. Delete the placeholder secret, so Strimzi can create the real one:

    kubectl -n noteflow delete secret noteflow-app

7b. Install the Strimzi operator (it watches only the noteflow namespace):

    helm repo add strimzi https://strimzi.io/charts/
    helm repo update
    helm install strimzi strimzi/strimzi-kafka-operator --version 1.4.0 -n strimzi --create-namespace --set watchNamespaces="{noteflow}"

    kubectl -n strimzi rollout status deploy/strimzi-cluster-operator
    kubectl get crd | grep strimzi

7c. Create the Kafka cluster, topic and user:

    kubectl apply -f k8s/kafka/
    kubectl -n noteflow wait kafka/noteflow --for=condition=Ready --timeout=15m
    kubectl -n noteflow get kafka,kafkanodepool,kafkatopic,kafkauser
    kubectl -n noteflow get secret noteflow-app

7d. Restart the backend, so it picks up the real Kafka password:

    kubectl -n noteflow rollout restart deploy/backend
    kubectl -n noteflow rollout status deploy/backend

What k8s/kafka/ creates:

| File       | Resource                | Result                                                        |
|------------|-------------------------|---------------------------------------------------------------|
| kafka.yaml | KafkaNodePool dual-role | 3 pods, each KRaft controller + broker, 20Gi each             |
| kafka.yaml | Kafka noteflow          | Listeners 9092 (SCRAM) and 9093 (TLS + SCRAM)                 |
| topic.yaml | KafkaTopic              | noteflow.imports: 3 partitions, 3 replicas, min ISR 2, 7 days |
| user.yaml  | KafkaUser noteflow-app  | SCRAM user + ACLs + Secret noteflow-app                       |

The app connects to noteflow-kafka-bootstrap:9092 (set in configmap.yaml).
Each Kafka pod needs 1.5Gi memory, so Kafka alone uses about 4.5Gi.


11. Step 8 - Worker
-------------------

    kubectl apply -f k8s/worker/
    kubectl -n noteflow rollout status deployment/worker --timeout=5m
    kubectl -n noteflow logs deploy/worker --tail=20

The worker waits for a ready backend, then joins consumer group
noteflow-import-workers. Two replicas share the topic's 3 partitions.
Its liveness probe fails if the heartbeat file is older than 120 seconds.


12. Step 9 - Frontend, Ingress and HTTPS
----------------------------------------

9a. Frontend:

    kubectl apply -f k8s/frontend/configmap.yaml
    kubectl apply -f k8s/frontend/deployment.yaml
    kubectl apply -f k8s/frontend/service.yaml
    kubectl -n noteflow rollout status deployment/frontend

Quick access without an Ingress:

    kubectl -n noteflow port-forward svc/frontend 8080:80

Then open http://localhost:8080.

9b. Caddy ingress controller (must be in namespace caddy-system, because the
NetworkPolicies allow traffic only from there):

    helm repo add caddy https://caddyserver.github.io/ingress/
    helm repo update
    helm install caddy caddy/caddy-ingress-controller --version 1.3.0 -n caddy-system --create-namespace --set replicaCount=1 --set minikube=true --set loadBalancer.enabled=false --set service.externalTrafficPolicy=null --set-string nodeSelector.ingress-ready=true

What these settings do:

| Setting                            | Why                                                     |
|------------------------------------|---------------------------------------------------------|
| replicaCount=1                     | Host ports 80/443 allow only one Caddy pod per node     |
| minikube=true                      | Chart switch that opens host ports 80/443 on the node   |
| loadBalancer.enabled=false         | kind has no cloud LoadBalancer (a ClusterIP is used)    |
| service.externalTrafficPolicy=null | Otherwise the install fails: not allowed on a ClusterIP |
| nodeSelector.ingress-ready=true    | Run on the node that has the 80/443 port mappings       |

9c. Two fixes for the Caddy pod (run once after the install, and again after
any "helm upgrade", which removes them):

    kubectl -n caddy-system patch deploy caddy-caddy-ingress-controller -p '{"spec":{"strategy":{"type":"Recreate","rollingUpdate":null},"template":{"spec":{"dnsConfig":{"options":[{"name":"ndots","value":"1"}]}}}}}'
    kubectl -n caddy-system rollout status deploy/caddy-caddy-ingress-controller
    kubectl get ingressclass               # caddy

| Fix      | Problem it solves                                                               |
|----------|---------------------------------------------------------------------------------|
| Recreate | A rolling restart hangs: the new pod cannot take ports 80/443 from the old one  |
| ndots 1  | The company DNS search domain (ad.rapidops.com) has a wildcard record, so names |
|          | like backend.noteflow.svc.cluster.local resolved to an outside IP (502 errors)  |

9d. Ingress:

    kubectl apply -f k8s/frontend/ingress.yaml
    kubectl -n noteflow get ingress noteflow

The Ingress has no tls: section and no TLS Secret on purpose. Caddy then
creates and renews the certificate for noteflow.localhost itself, from its own
local CA, and redirects HTTP to HTTPS. (With this controller version, a host
listed under tls: is excluded from automatic HTTPS, and a Secret certificate
is only loaded after a later config change, so HTTPS broke after every
restart.) Service ports in the Ingress are numbers, because the controller
does not resolve port names.

9e. Open the app and test:

    curl -sk https://noteflow.localhost/health                                  # {"status":"ok"}
    curl -sk -o /dev/null -w "%{http_code}\n" https://noteflow.localhost/       # 200
    curl -s  -o /dev/null -w "%{http_code}\n" http://noteflow.localhost/        # 308 (to https)

| Page     | URL                             |
|----------|---------------------------------|
| App      | https://noteflow.localhost      |
| API docs | https://noteflow.localhost/docs |

No port-forward is needed. The route stays up as long as the cluster runs.

9f. Remove the browser warning (optional). Export Caddy's root certificate:

    mkdir -p ~/.noteflow-certs
    kubectl -n caddy-system get secret caddy.ingress--pki.authorities.local.root.crt -o jsonpath='{.data.value}' | base64 -d > ~/.noteflow-certs/caddy-root.crt
    curl -s --cacert ~/.noteflow-certs/caddy-root.crt https://noteflow.localhost/health

Then import ~/.noteflow-certs/caddy-root.crt as a trusted authority:

| Browser | Where                                                                                   |
|---------|-----------------------------------------------------------------------------------------|
| Chrome  | Settings > Privacy and security > Security > Manage certificates > Authorities > Import |
| Firefox | Settings > Privacy & Security > Certificates > View Certificates > Authorities > Import |

Tick "Trust this certificate for identifying websites". The root is valid for
10 years, but it changes if the cluster is recreated (export it again then).

If noteflow.localhost does not resolve on your machine:

    grep -q noteflow.localhost /etc/hosts || echo "127.0.0.1 noteflow.localhost" | sudo tee -a /etc/hosts

Login: user admin, password = ADMIN_PASSWORD from k8s/secrets.yaml.
SEED_DUMMY_DATA is "false", so the app starts empty.

Final check of everything:

    kubectl -n noteflow get pods,svc,pvc,ingress,hpa,pdb

| Pod                      | Ready | Kind                 | Managed by |
|--------------------------|-------|----------------------|------------|
| postgres-0               | 1/1   | StatefulSet          | Kubernetes |
| redis-0                  | 1/1   | StatefulSet          | Kubernetes |
| clickhouse-0             | 1/1   | StatefulSet          | Kubernetes |
| noteflow-dual-role-0/1/2 | 1/1   | KafkaNodePool        | Strimzi    |
| noteflow-entity-operator | 2/2   | Deployment           | Strimzi    |
| backend (2 pods)         | 1/1   | Deployment + HPA 2-6 | Kubernetes |
| worker (2 pods)          | 1/1   | Deployment           | Kubernetes |
| frontend (2 pods)        | 1/1   | Deployment + HPA 2-4 | Kubernetes |
| postgres-backup          | -     | CronJob (02:30 UTC)  | Kubernetes |


13. Step 10 - Verify Production Behaviour
-----------------------------------------

Run these after the first deploy and after any manifest change.

| Test | What you do                    | Proves                   | Pass when                                  |
|------|--------------------------------|--------------------------|--------------------------------------------|
| 10.1 | Run a root pod                 | Pod Security is enforced | Forbidden: violates PodSecurity            |
| 10.2 | Reach Postgres from other pods | NetworkPolicies work     | Unlabelled pod times out, backend connects |
| 10.3 | Restart backend under load     | Zero-downtime rollout    | Only 200 responses                         |
| 10.4 | Delete pods                    | Self-healing             | Pods come back, data intact                |
| 10.5 | kubectl get hpa                | Autoscaling is ready     | CPU and memory % shown                     |
| 10.6 | Import a CSV in the UI         | Kafka pipeline works     | Job completed, notes visible               |
| 10.7 | Run the backup job             | Backups work             | "backup written: ...sql.gz"                |

10.1 Pod Security:

    kubectl -n noteflow run psa-test --image=busybox:1.37 --restart=Never -- sleep 5
    # Error from server (Forbidden): ... violates PodSecurity "restricted:latest"

10.2 NetworkPolicies:

    RESTRICTED='{"spec":{"securityContext":{"runAsNonRoot":true,"runAsUser":1000,"seccompProfile":{"type":"RuntimeDefault"}},"containers":[{"name":"t","image":"busybox:1.37","command":["nc","-zv","-w","3","postgres","5432"],"securityContext":{"allowPrivilegeEscalation":false,"capabilities":{"drop":["ALL"]}}}]}}'

    kubectl -n noteflow run np-denied --rm -i --restart=Never --image=busybox:1.37 --overrides="$RESTRICTED"
    # timed out                -> blocked by default-deny

    kubectl -n noteflow run np-allowed --rm -i --restart=Never --image=busybox:1.37 --labels=app.kubernetes.io/name=backend --overrides="$RESTRICTED"
    # postgres:5432 open       -> allowed for backend pods

10.3 Zero-downtime rollout (two terminals):

    # Terminal 1
    kubectl -n noteflow port-forward svc/backend 8000:8000
    # Terminal 2
    while true; do curl -s -o /dev/null -w "%{http_code} " localhost:8000/health; sleep 0.3; done
    # Terminal 3
    kubectl -n noteflow rollout restart deploy/backend

Terminal 2 should show only 200. Note: port-forward is tied to one pod, so
for a true test use the Ingress URL from Step 9 in terminal 2 instead.

10.4 Self-healing:

    kubectl -n noteflow delete pod -l app.kubernetes.io/name=backend
    kubectl -n noteflow get pods -l app.kubernetes.io/name=backend -w

    kubectl -n noteflow delete pod redis-0
    kubectl -n noteflow get pod redis-0 -w        # same name, same volume

10.5 Autoscaling:

    kubectl -n noteflow get hpa
    # backend   cpu: 3%/70%, memory: 40%/80%   2   6   2

10.6 Kafka import: in the UI open All Notes -> Import and upload a small CSV
(title,content). Then:

    kubectl -n noteflow logs deploy/worker --tail=20

10.7 Backups:

    kubectl -n noteflow create job --from=cronjob/postgres-backup backup-now
    kubectl -n noteflow logs job/backup-now -f
    kubectl -n noteflow delete job backup-now


14. Optional - Import Your Docker Compose Data
---------------------------------------------

Warning: this replaces the cluster database with your Compose data. The admin
password becomes the one stored in that data.

| Step | Action                     | Command                                 |
|------|----------------------------|-----------------------------------------|
| 1    | Dump Compose Postgres      | see below                               |
| 2    | Stop writes in the cluster | scale backend and worker to 0           |
| 3    | Recreate and restore       | see below                               |
| 4    | Start the app again        | scale backend and worker to 2           |
| 5    | Check the ClickHouse sync  | backend logs show "[clickhouse] synced" |

    # 1. Dump from Docker Compose
    docker compose start postgres
    docker exec noteflow-postgres pg_dump -U noteflow -d noteflow --no-owner | gzip > /tmp/noteflow.sql.gz
    docker compose stop postgres

    # 2. Stop app writes
    kubectl -n noteflow scale deploy/backend deploy/worker --replicas=0

    # 3. Recreate the database and restore
    kubectl -n noteflow exec postgres-0 -- psql -U noteflow -d postgres -c "DROP DATABASE noteflow WITH (FORCE);" -c "CREATE DATABASE noteflow OWNER noteflow;"
    gunzip -c /tmp/noteflow.sql.gz | kubectl -n noteflow exec -i postgres-0 -- psql -q -U noteflow -d noteflow

    # 4. Start again (the HPA takes over the backend count)
    kubectl -n noteflow scale deploy/backend deploy/worker --replicas=2

    # 5. Backend copies every note into ClickHouse on start
    kubectl -n noteflow logs deploy/backend | grep '\[clickhouse\]'

Existing dumps are also in backups/ (gunzip -c backups/<file>.sql.gz | ...).


15. Day-2 Operations
--------------------

Releases:

| Task                 | Command                                                          |
|----------------------|------------------------------------------------------------------|
| Build a new version  | docker build -t noteflow-backend:1.0.1 backend                   |
| Load it into kind    | kind load docker-image noteflow-backend:1.0.1 --name k8          |
| Use it               | change image: in k8s/backend/ and k8s/worker/ deployment.yaml    |
| Preview changes      | kubectl diff -f k8s/backend/ -f k8s/worker/                      |
| Apply                | kubectl apply -f k8s/backend/ -f k8s/worker/                     |
| Roll back            | kubectl -n noteflow rollout undo deploy/backend                  |
| History              | kubectl -n noteflow rollout history deploy/backend               |
| Restart after config | kubectl -n noteflow rollout restart deploy/backend deploy/worker |

Observe:

| Task                | Command                                                       |
|---------------------|---------------------------------------------------------------|
| All resources       | kubectl -n noteflow get pods,svc,pvc,ingress,hpa,pdb          |
| Logs (all replicas) | kubectl -n noteflow logs -l app.kubernetes.io/name=backend -f |
| Events              | kubectl -n noteflow get events --sort-by=.lastTimestamp       |
| Resource usage      | kubectl top pods -n noteflow                                  |

Data:

| Task            | Command                                                                                          |
|-----------------|--------------------------------------------------------------------------------------------------|
| psql shell      | kubectl -n noteflow exec -it postgres-0 -- psql -U noteflow -d noteflow                          |
| Local DB tool   | kubectl -n noteflow port-forward svc/postgres 5432:5432                                          |
| ClickHouse HTTP | kubectl -n noteflow port-forward svc/clickhouse 8123:8123                                        |
| Redis CLI       | kubectl -n noteflow exec -it redis-0 -- sh -c 'redis-cli -a "$REDIS_PASSWORD" --no-auth-warning' |
| Backup now      | kubectl -n noteflow create job --from=cronjob/postgres-backup backup-now                         |

Security and lifecycle:

| Task                  | Command                                                                         |
|-----------------------|---------------------------------------------------------------------------------|
| Rotate Kafka password | kubectl -n noteflow delete secret noteflow-app, then restart backend and worker |
| Pause the cluster     | docker stop k8-control-plane                                                    |
| Resume the cluster    | docker start k8-control-plane                                                   |


16. Best Practices Applied
--------------------------

| Practice                    | How it is applied here                                                     |
|-----------------------------|----------------------------------------------------------------------------|
| Declarative config          | Everything is YAML in k8s/, applied with kubectl                           |
| Immutable image tags        | 1.0.0, 1.0.1, ... never latest                                             |
| Least privilege             | Restricted PSA, non-root, read-only root FS, no capabilities, no SA token  |
| Secrets out of Git          | secrets.yaml is local only; Kafka password generated by Strimzi            |
| Right workload type         | Deployments for stateless apps, StatefulSets for data, operator for Kafka  |
| Health checks               | Startup + readiness (/health, checks DB) + liveness (/livez, process only) |
| Resource management         | Requests and limits on every container, LimitRange, ResourceQuota          |
| Availability                | HPAs, PDBs, maxUnavailable 0 rollouts, preStop drain, topology spread      |
| Network segmentation        | Default-deny ingress with explicit allow rules                             |
| Encryption in transit       | HTTPS at the Caddy ingress; Kafka TLS listener on 9093                     |
| Data protection             | PVC Retain policy, Strimzi deleteClaim false, nightly pg_dump              |
| Operators for complex state | Strimzi handles Kafka upgrades, topics, users and certificates             |
| Namespace isolation         | noteflow (app), strimzi (operator), caddy-system (ingress)                 |


17. Troubleshooting
-------------------

Cluster:

| Symptom                                            | Cause                   | Fix                                                  |
|----------------------------------------------------|-------------------------|------------------------------------------------------|
| kube-proxy CrashLoopBackOff, "too many open files" | inotify limit reached   | Raise the limits (Step 0), then recreate the cluster |
| PVCs stay Pending                                  | Provisioner not running | kubectl -n local-path-storage get pods               |
| postgres-backups PVC Pending                       | No backup has run yet   | Normal; run a backup job to bind it                  |
| HPA shows <unknown>                                | metrics-server missing  | Install it (Step 2)                                  |

Pods:

| Symptom                              | Cause                      | Fix                                                      |
|--------------------------------------|----------------------------|----------------------------------------------------------|
| ErrImageNeverPull / ImagePullBackOff | Image not loaded into kind | kind load docker-image noteflow-backend:1.0.0 --name k8  |
| secret "noteflow-app" not found      | Kafka not deployed yet     | Placeholder secret (Step 6) or wait for Strimzi (Step 7) |
| secret "noteflow-secrets" not found  | Step 4 skipped             | Apply k8s/secrets.yaml; pods recover by themselves       |
| violates PodSecurity "restricted"    | securityContext removed    | Restore runAsNonRoot, seccompProfile, drop ALL           |
| OOMKilled                            | Memory limit too small     | Raise the limit in the manifest and apply again          |
| Backend stuck in Init:0/1            | Postgres not ready         | kubectl -n noteflow logs postgres-0                      |
| Worker stuck in Init:0/1             | No ready backend           | Check the backend first                                  |
| CrashLoopBackOff                     | App error                  | kubectl -n noteflow logs <pod> --previous                |

Kafka:

| Symptom                     | Cause                                  | Fix                                                     |
|-----------------------------|----------------------------------------|---------------------------------------------------------|
| Kafka never Ready           | Low memory, or operator not watching   | kubectl -n strimzi logs deploy/strimzi-cluster-operator |
| no matches for kind "Kafka" | Strimzi not installed                  | Install the operator first (Step 7b)                    |
| Imports fail with 503       | Backend still has placeholder password | kubectl -n noteflow rollout restart deploy/backend      |

Access:

| Symptom                          | Cause                             | Fix                                                            |
|----------------------------------|-----------------------------------|----------------------------------------------------------------|
| Connection refused on :443       | No 80/443 mapping, or Caddy down  | docker port k8-control-plane; kubectl -n caddy-system get pods |
| Browser certificate warning      | Caddy root CA not trusted         | Import caddy-root.crt (Step 9f), restart the browser           |
| 404 from Caddy                   | Ingress host does not match URL   | kubectl -n noteflow get ingress noteflow                       |
| 502 from Caddy                   | DNS or port problem in Caddy      | Re-run the patch in Step 9c; Ingress ports must be numbers     |
| TLS error "internal error"       | Host listed under tls: in Ingress | Remove the tls: section (Step 9d)                              |
| Caddy rollout hangs              | Old pod holds ports 80/443        | Re-run the patch in Step 9c (Recreate strategy)                |
| Analytics say "source: postgres" | ClickHouse down or not synced     | kubectl -n noteflow get pod clickhouse-0, check backend logs   |


18. Clean Up
------------

| Level         | What it removes                                | Data lost? |
|---------------|------------------------------------------------|------------|
| App only      | NoteFlow workloads; operators and cluster stay | No         |
| App + data    | Also deletes the PVCs                          | Yes        |
| Operators     | Strimzi, Caddy, metrics-server                 | No         |
| Whole cluster | Everything in kind                             | Yes        |

App only (PVCs are kept by design):

    kubectl delete -f k8s/ -R

Also delete the data:

    kubectl -n noteflow delete pvc --all

Operators:

    helm -n caddy-system uninstall caddy
    helm -n strimzi uninstall strimzi
    helm -n kube-system uninstall metrics-server

Whole cluster:

    kind delete cluster --name k8


19. Moving to a Real Cluster
----------------------------

The same k8s/ manifests deploy to GKE, EKS or AKS.

| Topic          | Local kind (this guide)      | Real cluster                                                 |
|----------------|------------------------------|--------------------------------------------------------------|
| Images         | kind load                    | Push to a registry; set the full image name in image:        |
| Ingress        | Caddy on host ports 80/443   | Caddy behind a cloud LoadBalancer, 2 replicas                |
| TLS            | Caddy local CA (automatic)   | Let's Encrypt: real host + controller ACME email (automatic) |
| Storage        | kind "standard" (local-path) | Cloud SSD class with snapshots (storageClassName)            |
| metrics-server | --kubelet-insecure-tls       | Default install (often preinstalled)                         |
| Kafka          | 3 pods on one node           | 3 pods on 3 nodes / zones                                    |
| Backups        | Kept inside the cluster      | Copy off-cluster; consider CloudNativePG or managed DB       |
| Secrets        | k8s/secrets.yaml             | Vault, cloud KMS or External Secrets                         |
