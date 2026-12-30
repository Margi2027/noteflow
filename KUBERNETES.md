NoteFlow on Kubernetes - Complete Guide
=======================================

Production-style deployment of NoteFlow on a local kind cluster, using the
manifests in k8s/, plain kubectl, and Helm for the two operators.

| Item           | Value                                                               |
|----------------|---------------------------------------------------------------------|
| Cluster        | kind cluster "k8" (context kind-k8), 1 node                         |
| Namespaces     | noteflow (app), noteflow-kafka (Kafka), strimzi, caddy-system       |
| Manifests      | k8s/ (one folder per service)                                       |
| App URL        | https://noteflow.localhost (Caddy ingress, TLS)                     |
| Kafka          | Strimzi 1.4.0 operator, 1 node (controller + broker), KRaft         |
| Ingress        | Caddy ingress controller (Helm), namespace caddy-system             |
| Security       | Restricted Pod Security, NetworkPolicies, non-root containers       |
| Resources      | About 5 GB free RAM, 4+ CPU cores, 100 GB disk                      |
| Quick commands | k8s.md (copy-paste steps, no explanations)                          |


Contents
--------

     1. Architecture
     2. Deployment Roadmap
     3. Step 0  - Prepare Your Machine
     4. Step 1  - The kind Cluster
     5. Step 2  - metrics-server (optional)
     6. Step 3  - Build and Load Images
     7. Step 4  - Namespaces, Config and Secrets
     8. Step 5  - PostgreSQL, Redis, ClickHouse
     9. Step 6  - Kafka (Strimzi)
    10. Step 7  - Backend
    11. Step 8  - Worker
    12. Step 9  - Frontend
    13. Step 10 - Caddy Ingress and HTTPS
    14. Step 11 - NetworkPolicies
    15. Step 12 - Verify Production Behaviour
    16. Optional - Import Your Docker Compose Data
    17. Day-2 Operations
    18. Best Practices Applied
    19. Troubleshooting
    20. Clean Up
    21. Moving to a Real Cluster


1. Architecture
---------------

                      Browser  ->  https://noteflow.localhost
                                        |
                                        v  laptop :443 -> kind node :443 (hostPort)
    +=============================== kind cluster "k8" ================================+
    |                                                                                  |
    |   caddy-system           strimzi                    kube-system (optional)       |
    |   +----------------+     +---------------------+    +----------------+           |
    |   | Caddy ingress  |     | Strimzi operator    |    | metrics-server |           |
    |   | TLS :443       |     | runs Kafka for us   |    | feeds the HPAs |           |
    |   +-------+--------+     +----------+----------+    +----------------+           |
    |           |                         | creates and manages                        |
    |   - - - - | - - - - - - - - - - - - | - - - - - - - - namespace noteflow-kafka - |
    |           |                         v                                            |
    |           |              +-------------------------------+                       |
    |           |              | noteflow-kafka-dual-role-0    |                       |
    |           |              | topic noteflow.imports        |                       |
    |           |              +---------------+---------------+                       |
    |           |                              ^                                       |
    |   - - - - | - - - - - - - - - - - - - - -|- - - - - - - - namespace noteflow - - -|
    |           |                              |  produce / consume :9092              |
    |     /api /health /docs     /             |                                       |
    |           |                |             |                                       |
    |           v                v             |                                       |
    |     +-----------+   +----------+         |         +-------------+               |
    |     | backend   |   | frontend |         +---------| worker (x1) |               |
    |     | 2-4 pods  |   | 1-3 pods |                   +------+------+               |
    |     +-----+-----+   +----------+                          |                      |
    |           |                                               |                      |
    |           v                                               v                      |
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

Without the Ingress, the frontend's Node server (frontend/server.mjs) also
proxies /api, /health and /docs to the backend. So
"kubectl port-forward svc/frontend" works on its own.

What runs where:

| Namespace          | Contents                                      | Installed by           |
|--------------------|-----------------------------------------------|------------------------|
| noteflow           | All application pods, Services, PVCs, Ingress | kubectl apply          |
| noteflow-kafka     | Kafka pod, entity operator, topic             | Strimzi (from k8s/kafka/) |
| strimzi            | Strimzi cluster operator                      | Helm                   |
| caddy-system       | Caddy ingress controller                      | Helm                   |
| kube-system        | metrics-server (plus Kubernetes system pods)  | Helm (optional)        |
| local-path-storage | kind's storage provisioner (creates the PVs)  | kind                   |

Helm vs. your own YAML: Helm installs tools made by others (the Strimzi
operator, the Caddy controller). Everything about NoteFlow itself, including
the Kafka cluster and the Ingress rules, is your own YAML in k8s/.


2. Deployment Roadmap
---------------------

| Step | What you do                        | Depends on | Time    |
|------|------------------------------------|------------|---------|
| 0    | Prepare your machine               | -          | 5 min   |
| 1    | Create or check the kind cluster   | 0          | 2 min   |
| 2    | Install metrics-server (optional)  | 1          | 2 min   |
| 3    | Build and load the app images      | 1          | 3 min   |
| 4    | Namespaces, config and secrets     | 1          | 1 min   |
| 5    | PostgreSQL, Redis, ClickHouse      | 4          | 3 min   |
| 6    | Kafka (Strimzi operator + cluster) | 4          | 3-5 min |
| 7    | Backend                            | 3, 5       | 2 min   |
| 8    | Worker                             | 6, 7       | 1 min   |
| 9    | Frontend                           | 3          | 1 min   |
| 10   | Caddy ingress and HTTPS            | 7, 9       | 3 min   |
| 11   | NetworkPolicies                    | 10         | 1 min   |
| 12   | Verify production behaviour        | all        | 10 min  |

Why this order:

    namespaces + config + secrets
         |
         v
    postgres --> redis --> clickhouse --> Strimzi --> Kafka --> topic
         |
         v
    backend  (init container waits for postgres:5432)
         |
         v
    worker   (init container waits for backend /health; consumes Kafka)
         |
         v
    frontend + Caddy ingress  -->  NetworkPolicies

The frontend depends on nothing at startup, so it can also go first.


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

Check free memory (available should be about 5 GB or more):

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

The file is kept outside k8s/ on purpose: it is a kind file, not a
Kubernetes object, so kubectl must never try to apply it. (The same is true
for k8s/caddy/values.yaml, a Helm values file: apply k8s/ folder by folder,
as in this guide, not with "kubectl apply -f k8s/ -R".)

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

Company network note: pods inherit the search domain ad.rapidops.com from
this machine. That domain has a wildcard DNS record, so a full name like
backend.noteflow.svc.cluster.local can resolve to 103.180.115.15 (a company
server) instead of the Service. Short names (postgres, backend) and
<service>.<namespace>.svc names work. That is why KAFKA_BOOTSTRAP ends in
".svc" and why Caddy needs the ndots patch in Step 10.


5. Step 2 - metrics-server (optional)
-------------------------------------

The HPAs need CPU and memory numbers. Without metrics-server they show
"<unknown>": they keep the minimum replica count but never scale up.

    helm repo add metrics-server https://kubernetes-sigs.github.io/metrics-server/
    helm repo update metrics-server
    helm install metrics-server metrics-server/metrics-server -n kube-system --set args={--kubelet-insecure-tls}

    kubectl -n kube-system rollout status deploy/metrics-server
    kubectl top nodes                      # numbers appear after about 1 minute

Note: --kubelet-insecure-tls is only for kind (self-signed kubelet
certificates). Never use it on a real cluster.


6. Step 3 - Build and Load Images
---------------------------------

Use immutable tags (1.0.0, 1.0.1, ...), never "latest". With
imagePullPolicy IfNotPresent, a reused tag is NOT reloaded by the node: a new
tag is what triggers a rolling update with the new code.

    docker build -t noteflow-backend:1.0.0  backend
    docker build -t noteflow-frontend:1.1.0 frontend

    kind load docker-image noteflow-backend:1.0.0  --name k8
    kind load docker-image noteflow-frontend:1.1.0 --name k8

Verify:

    docker exec k8-control-plane crictl images | grep noteflow

| Image                                       | How it reaches the node       |
|---------------------------------------------|-------------------------------|
| noteflow-backend, noteflow-frontend         | kind load (built locally)     |
| postgres, redis, clickhouse, busybox, Kafka | Pulled from public registries |

The worker uses the same noteflow-backend image, with another command.

Frontend image (frontend/Dockerfile): stage 1 runs "npm ci && npm run build",
stage 2 is node:22-alpine running "node server.mjs" as the non-root user
"node" (uid 1000) on port 8080. No nginx and no ConfigMap: server.mjs serves
dist/, falls back to index.html for app routes, caches /assets/ for a year,
and proxies /api, /health, /docs and /openapi.json to BACKEND_URL
(default http://backend:8000). The Vite dev server (port 5173) is only for
local coding.


7. Step 4 - Namespaces, Config and Secrets
------------------------------------------

    kubectl apply -f k8s/namespace.yaml
    kubectl apply -f k8s/configmap.yaml
    kubectl apply -f k8s/secrets.yaml

namespace.yaml creates both namespaces (noteflow and noteflow-kafka, both
Pod Security "restricted"), plus a LimitRange (default container resources)
and a ResourceQuota (8 CPU, 16Gi memory, 200Gi storage) in noteflow.

Secret keys (k8s/secrets.yaml, template in k8s/secrets.yaml.example):

| Key                 | Used by                           | Generate with        |
|---------------------|-----------------------------------|----------------------|
| POSTGRES_PASSWORD   | postgres, backend, worker, backup | openssl rand -hex 24 |
| REDIS_PASSWORD      | redis, backend, worker            | openssl rand -hex 24 |
| CLICKHOUSE_PASSWORD | clickhouse, backend, worker       | openssl rand -hex 24 |
| JWT_SECRET          | backend                           | openssl rand -hex 32 |
| ADMIN_PASSWORD      | first admin login                 | you choose           |

Kafka has no password (see Step 6). Hex values are safe inside connection
URLs. Never commit k8s/secrets.yaml (it is in .gitignore).

ConfigMap vs. Secret: hostnames, ports, database names and the Kafka address
are not sensitive, so they live in the ConfigMap noteflow-config. Passwords
live in the Secret. The Deployments read both and build DATABASE_URL and
REDIS_URL from them.

Verify:

    kubectl get ns noteflow noteflow-kafka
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

Each store is a StatefulSet (stable name, its own volume) with a normal
Service for clients and a headless Service for the StatefulSet.

ClickHouse settings are in a ConfigMap inside k8s/clickhouse/statefulset.yaml
(key noteflow.yaml, mounted with subPath as
/etc/clickhouse-server/config.d/noteflow.yaml). The file extension must match
the content: YAML in a .xml file makes ClickHouse crash on startup.

postgres-backups stays Pending until the first backup job runs. This is
normal: kind's storage binds a volume only when a pod uses it.


9. Step 6 - Kafka (Strimzi)
---------------------------

Kafka runs in its own namespace, noteflow-kafka. Strimzi has two layers:

    Layer 1  helm install strimzi ...   -> the operator + new resource types
                                           (Kafka, KafkaNodePool, KafkaTopic)
    Layer 2  kubectl apply k8s/kafka/   -> your Kafka cluster and topic; the
                                           operator creates the real pods,
                                           Services and volumes from them

6a. Install the Strimzi operator (it watches only noteflow-kafka, and builds
pods that pass the "restricted" Pod Security level):

    helm repo add strimzi https://strimzi.io/charts/
    helm repo update strimzi
    helm install strimzi strimzi/strimzi-kafka-operator --version 1.4.0 \
      --namespace strimzi --create-namespace \
      --set watchNamespaces="{noteflow-kafka}" \
      --set 'extraEnvs[0].name=STRIMZI_POD_SECURITY_PROVIDER_CLASS' \
      --set 'extraEnvs[0].value=restricted'

    kubectl -n strimzi rollout status deploy/strimzi-cluster-operator
    kubectl get crd | grep strimzi

6b. Create the Kafka cluster, then the topic:

    kubectl apply -f k8s/kafka/cluster.yaml -f k8s/kafka/nodepool.yaml
    kubectl -n noteflow-kafka wait kafka/noteflow-kafka --for=condition=Ready --timeout=15m
    kubectl apply -f k8s/kafka/topic.yaml
    kubectl -n noteflow-kafka get kafka,kafkanodepool,kafkatopic,pods

What k8s/kafka/ creates:

| File          | Resource                | Result                                                       |
|---------------|-------------------------|--------------------------------------------------------------|
| cluster.yaml  | Kafka noteflow-kafka    | Kafka 4.4.0, listener "plain" on 9092 (no TLS, no password)  |
|               |                         | + entity operator (topic operator) with restricted security  |
| nodepool.yaml | KafkaNodePool dual-role | 1 pod, KRaft controller + broker, 1Gi memory, 20Gi volume    |
| topic.yaml    | KafkaTopic              | noteflow.imports: 3 partitions, 1 replica, 7 days, 10 MiB    |

Strimzi naming rules:

| Thing             | Name                                                   |
|-------------------|--------------------------------------------------------|
| Kafka pod         | <kafka-name>-<pool-name>-<n> = noteflow-kafka-dual-role-0 |
| Bootstrap Service | <kafka-name>-kafka-bootstrap = noteflow-kafka-kafka-bootstrap |
| Label on pool and topic | strimzi.io/cluster: noteflow-kafka (= Kafka metadata.name) |

If the strimzi.io/cluster label does not match the Kafka name, the topic or
node pool is silently ignored (never Ready).

Security without a password: the listener's networkPolicyPeers make Strimzi
create a NetworkPolicy that lets only pods labelled
app.kubernetes.io/name=backend or worker in namespace noteflow connect.
Pods run non-root with a read-only root filesystem (template sections).

The app connects to noteflow-kafka-kafka-bootstrap.noteflow-kafka.svc:9092
(KAFKA_BOOTSTRAP in configmap.yaml). The name ends in ".svc", not
".svc.cluster.local", because of the company DNS search domain (Step 1).

Memory: the Kafka container has a 1Gi limit and a 512m Java heap
(-Xms/-Xmx). Keep the heap at about half the container memory; the rest is
used by the OS page cache.

1 replica is for learning on one machine. Production uses 3 nodes and
replication factor 3 (see section 21).


10. Step 7 - Backend
--------------------

    kubectl apply -f k8s/backend/
    kubectl -n noteflow rollout status deployment/backend --timeout=6m

Verify:

    kubectl -n noteflow logs deploy/backend --tail=50
    kubectl -n noteflow port-forward svc/backend 8000:8000 &
    curl -s localhost:8000/health; echo         # {"status":"ok"}
    kill %1

What is in k8s/backend/:

| Resource       | Why                                                                |
|----------------|--------------------------------------------------------------------|
| ServiceAccount | Own identity; no API token mounted (the app never calls the API)   |
| Deployment     | Stateless FastAPI pods (all data lives in the data stores)         |
| HPA            | 2-4 pods by CPU and memory (needs metrics-server to scale)         |
| PDB            | Keeps at least 1 pod running during node drains                    |
| Service        | Stable name backend:8000 for the frontend, worker and Ingress      |

Key parts of the Deployment:

- initContainer wait-for-postgres: the backend starts only once PostgreSQL
  answers on port 5432.
- envFrom the ConfigMap + env from the Secret; DATABASE_URL and REDIS_URL are
  assembled from both.
- Probes: startupProbe /livez (up to 5 minutes), readinessProbe /health
  (checks Postgres; an unready pod gets no traffic), livenessProbe /livez
  (process only, so a database outage does not restart every pod).
- runAsUser 10001 matches the "app" user in backend/Dockerfile. The root
  filesystem is read-only, so /tmp is an emptyDir volume.

On startup the backend creates the tables and the admin user, then copies
all notes into ClickHouse. With 2 replicas, a Postgres advisory lock makes
the second one wait for the first. This is normal.

topologySpreadConstraints spread replicas across nodes and zones. On the
single-node kind cluster they have no effect (whenUnsatisfiable:
ScheduleAnyway), but keep them for a real multi-node cluster.


11. Step 8 - Worker
-------------------

    kubectl apply -f k8s/worker/
    kubectl -n noteflow rollout status deployment/worker --timeout=5m
    kubectl -n noteflow logs deploy/worker --tail=20

The worker is the same image as the backend, started with
"python -m app.worker". It is a Kafka consumer: nothing connects to it, so it
has no Service, no port and no readiness probe.

- initContainer wait-for-backend: the backend creates the tables the worker
  needs, so the worker waits for backend /health.
- livenessProbe: the consumer loop touches /tmp/worker-heartbeat about every
  second; a file older than 120 seconds means the loop is stuck.
- Fewer secrets than the backend: no JWT_SECRET or ADMIN_PASSWORD.
- PDB maxUnavailable: 1. With 1 replica, minAvailable: 1 would mean the pod
  can never be evicted, so "kubectl drain" would wait forever. (The backend
  keeps minAvailable: 1 because its HPA always runs at least 2 pods.)
- replicas: 1. All workers join consumer group noteflow-import-workers and
  share the topic's 3 partitions, so more than 3 workers would sit idle.

Verify the worker joined Kafka (each partition shows a CONSUMER-ID, LAG 0
means every message is processed):

    kubectl -n noteflow-kafka exec noteflow-kafka-dual-role-0 -- \
      bin/kafka-consumer-groups.sh --bootstrap-server localhost:9092 \
      --describe --group noteflow-import-workers


12. Step 9 - Frontend
---------------------

    kubectl apply -f k8s/frontend/deployment.yaml -f k8s/frontend/service.yaml
    kubectl -n noteflow rollout status deployment/frontend

| Resource       | Why                                                        |
|----------------|------------------------------------------------------------|
| ServiceAccount | Own identity, no API token                                 |
| Deployment     | node server.mjs on port 8080 as uid 1000, read-only FS     |
| HPA            | 1-3 pods by CPU                                            |
| PDB            | maxUnavailable 1: drains may evict the single pod          |
| Service        | frontend:80 -> targetPort "http" (containerPort 8080)      |

Why port 8080 and not 80: a non-root process cannot listen on ports below
1024. The Service hides this: everyone else uses frontend:80.

Quick access without an Ingress:

    kubectl -n noteflow port-forward svc/frontend 8080:80

Then open http://localhost:8080.


13. Step 10 - Caddy Ingress and HTTPS
-------------------------------------

Same two layers as Kafka: Helm installs the Caddy controller, and your own
k8s/frontend/ingress.yaml holds the routing rules.

    Browser -> laptop :443 -> kind node :443 (extraPortMappings)
            -> Caddy pod (hostPort 443) -> Ingress rules -> backend / frontend

10a. Install the controller with Helm and the values file k8s/caddy/values.yaml:

    helm repo add caddy https://caddyserver.github.io/ingress/
    helm repo update caddy
    helm upgrade --install caddy-ingress-controller caddy/caddy-ingress-controller \
      --version 1.3.0 -n caddy-system --create-namespace -f k8s/caddy/values.yaml

"upgrade --install" installs the first time and upgrades later, so the same
command applies any change to the values file. The release name is also the
Deployment name: caddy-ingress-controller.

What k8s/caddy/values.yaml sets:

| Setting                              | Why                                                       |
|--------------------------------------|-----------------------------------------------------------|
| replicaCount: 1                      | One node: only one pod can hold host ports 80/443         |
| minikube: true                       | Chart switch that adds hostPort 80/443 (works on kind too) |
| loadBalancer.enabled: false          | kind has no cloud LoadBalancer (it would stay <pending>)  |
| service.externalTrafficPolicy: null  | Chart bug: the install fails, the field is invalid on a   |
|                                      | ClusterIP Service                                         |
| nodeSelector ingress-ready: "true"   | Run on the node that has the 80/443 port mappings         |
| ingressController.className: caddy   | Ingresses with ingressClassName: caddy belong to Caddy    |
| resources                            | Small requests and limits for a laptop                    |

caddy-system is not "restricted" like noteflow: hostPort and binding ports
80/443 are not allowed at that level. That is normal for ingress controllers
and why they get their own namespace.

10b. Two fixes the chart has no setting for:

    kubectl patch deployment caddy-ingress-controller -n caddy-system --type merge -p \
    '{"spec":{"strategy":{"type":"Recreate","rollingUpdate":null},"template":{"spec":{"dnsConfig":{"options":[{"name":"ndots","value":"1"}]}}}}}'
    kubectl -n caddy-system rollout status deploy/caddy-ingress-controller

| Fix      | Problem it solves                                                                |
|----------|----------------------------------------------------------------------------------|
| ndots 1  | Caddy proxies to <svc>.<ns>.svc.cluster.local (4 dots). With the default ndots:5 |
|          | the pod tries the search domains first and the company wildcard               |
|          | (ad.rapidops.com) answers with 103.180.115.15: 502 on /health, 403 on /.      |
|          | ndots:1 looks the name up exactly as written first.                           |
| Recreate | A rolling update starts the new pod first, but it cannot take ports 80/443     |
|          | from the old one, so it waits forever. Recreate stops the old pod first.      |

Check the patch after the install and after any "helm upgrade" (run it again
if it is missing; running it twice is harmless):

    kubectl get deploy caddy-ingress-controller -n caddy-system \
      -o jsonpath='{.spec.template.spec.dnsConfig}{"\n"}{.spec.strategy.type}{"\n"}'

Note: "kubectl get ingressclass" shows nothing. The chart does not create an
IngressClass object; Caddy v0.2.1 matches Ingresses by the class name anyway.

10c. Ingress:

    kubectl apply -f k8s/frontend/ingress.yaml
    kubectl -n noteflow get ingress noteflow

ADDRESS stays empty on kind (no load balancer). This is normal.

The Ingress has no tls: section and no TLS Secret on purpose. Caddy then
creates and renews the certificate for noteflow.localhost itself, from its own
local CA, and redirects HTTP to HTTPS. (With this controller version, a host
listed under tls: is excluded from automatic HTTPS, and a Secret certificate
is only loaded after a later config change, so HTTPS broke after every
restart.) Service ports in the Ingress are numbers, because the controller
does not resolve port names.

Why noteflow.localhost: *.localhost resolves to 127.0.0.1 on its own (no
/etc/hosts entry) and Caddy issues a local certificate for it automatically.
On this machine noteflow.internal resolves to the company wildcard IP, and
a made-up ending like .dns gets no automatic certificate.

10d. Open the app and test:

    curl -sk https://noteflow.localhost/health                                  # {"status":"ok"}
    curl -sk -o /dev/null -w "%{http_code}\n" https://noteflow.localhost/       # 200
    curl -s  -o /dev/null -w "%{http_code}\n" http://noteflow.localhost/        # 308 (to https)

| Page     | URL                             |
|----------|---------------------------------|
| App      | https://noteflow.localhost      |
| API docs | https://noteflow.localhost/docs |

No port-forward is needed. The route stays up as long as the cluster runs.

10e. Remove the browser warning (optional). Export Caddy's root certificate:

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

Login: user admin, password = ADMIN_PASSWORD from k8s/secrets.yaml.
SEED_DUMMY_DATA is "true" in configmap.yaml, so new accounts get demo notes.
Set it to "false" for an empty start (and always in production).


14. Step 11 - NetworkPolicies
-----------------------------

    kubectl apply -f k8s/network-policies.yaml
    kubectl -n noteflow get networkpolicy

Default: deny all inbound traffic in namespace noteflow, then allow only:

| To         | Allowed from                          | Port |
|------------|---------------------------------------|------|
| frontend   | caddy-system namespace                | 8080 |
| backend    | caddy-system, frontend, worker        | 8000 |
| postgres   | backend, worker, postgres-backup      | 5432 |
| redis      | backend, worker                       | 6379 |
| clickhouse | backend, worker                       | 8123 |
| kafka      | backend, worker (policy from Strimzi) | 9092 |

The policies are "Ingress" only (inbound). Outbound traffic, such as
backend -> Kafka in noteflow-kafka, is not restricted. Run the curl checks
from 10d again afterwards.


15. Step 12 - Verify Production Behaviour
-----------------------------------------

Final check of everything:

    kubectl -n noteflow get pods,svc,pvc,ingress,hpa,pdb
    kubectl -n noteflow-kafka get pods,kafka,kafkatopic
    kubectl -n caddy-system get pods

| Pod                            | Ready | Kind                 | Namespace      | Managed by |
|--------------------------------|-------|----------------------|----------------|------------|
| postgres-0                     | 1/1   | StatefulSet          | noteflow       | Kubernetes |
| redis-0                        | 1/1   | StatefulSet          | noteflow       | Kubernetes |
| clickhouse-0                   | 1/1   | StatefulSet          | noteflow       | Kubernetes |
| backend (2 pods)               | 1/1   | Deployment + HPA 2-4 | noteflow       | Kubernetes |
| worker (1 pod)                 | 1/1   | Deployment           | noteflow       | Kubernetes |
| frontend (1 pod)               | 1/1   | Deployment + HPA 1-3 | noteflow       | Kubernetes |
| postgres-backup                | -     | CronJob (02:30 UTC)  | noteflow       | Kubernetes |
| noteflow-kafka-dual-role-0     | 1/1   | KafkaNodePool        | noteflow-kafka | Strimzi    |
| noteflow-kafka-entity-operator | 1/1   | Deployment           | noteflow-kafka | Strimzi    |
| strimzi-cluster-operator       | 1/1   | Deployment           | strimzi        | Helm       |
| caddy-ingress-controller       | 1/1   | Deployment           | caddy-system   | Helm       |

Run these tests after the first deploy and after any manifest change.

| Test | What you do                    | Proves                   | Pass when                                  |
|------|--------------------------------|--------------------------|--------------------------------------------|
| 12.1 | Run a root pod                 | Pod Security is enforced | Forbidden: violates PodSecurity            |
| 12.2 | Reach Postgres from other pods | NetworkPolicies work     | Unlabelled pod times out, backend connects |
| 12.3 | Restart backend under load     | Zero-downtime rollout    | Only 200 responses                         |
| 12.4 | Delete pods                    | Self-healing             | Pods come back, data intact                |
| 12.5 | kubectl get hpa                | Autoscaling is ready     | CPU and memory % shown (metrics-server)    |
| 12.6 | Import a CSV in the UI         | Kafka pipeline works     | Job completed, notes visible               |
| 12.7 | Run the backup job             | Backups work             | "backup written: ...sql.gz"                |

12.1 Pod Security:

    kubectl -n noteflow run psa-test --image=busybox:1.37 --restart=Never -- sleep 5
    # Error from server (Forbidden): ... violates PodSecurity "restricted:latest"

12.2 NetworkPolicies (after Step 11):

    RESTRICTED='{"spec":{"securityContext":{"runAsNonRoot":true,"runAsUser":1000,"seccompProfile":{"type":"RuntimeDefault"}},"containers":[{"name":"t","image":"busybox:1.37","command":["nc","-zv","-w","3","postgres","5432"],"securityContext":{"allowPrivilegeEscalation":false,"capabilities":{"drop":["ALL"]}}}]}}'

    kubectl -n noteflow run np-denied --rm -i --restart=Never --image=busybox:1.37 --overrides="$RESTRICTED"
    # timed out                -> blocked by default-deny

    kubectl -n noteflow run np-allowed --rm -i --restart=Never --image=busybox:1.37 --labels=app.kubernetes.io/name=backend --overrides="$RESTRICTED"
    # postgres:5432 open       -> allowed for backend pods

12.3 Zero-downtime rollout (two terminals):

    # Terminal 1
    while true; do curl -sk -o /dev/null -w "%{http_code} " https://noteflow.localhost/health; sleep 0.3; done
    # Terminal 2
    kubectl -n noteflow rollout restart deploy/backend

Terminal 1 should show only 200.

12.4 Self-healing:

    kubectl -n noteflow delete pod -l app.kubernetes.io/name=backend
    kubectl -n noteflow get pods -l app.kubernetes.io/name=backend -w

    kubectl -n noteflow delete pod redis-0
    kubectl -n noteflow get pod redis-0 -w        # same name, same volume

12.5 Autoscaling (needs metrics-server, Step 2):

    kubectl -n noteflow get hpa
    # backend   cpu: 3%/70%, memory: 40%/80%   2   4   2

12.6 Kafka import: in the UI open All Notes -> Import and upload a small CSV
(title,content). Then:

    kubectl -n noteflow logs deploy/worker --tail=20

12.7 Backups:

    kubectl -n noteflow create job --from=cronjob/postgres-backup backup-now
    kubectl -n noteflow logs job/backup-now -f
    kubectl -n noteflow delete job backup-now


16. Optional - Import Your Docker Compose Data
---------------------------------------------

Warning: this replaces the cluster database with your Compose data. The admin
password becomes the one stored in that data.

| Step | Action                     | Command                                 |
|------|----------------------------|-----------------------------------------|
| 1    | Dump Compose Postgres      | see below                               |
| 2    | Stop writes in the cluster | scale backend and worker to 0           |
| 3    | Recreate and restore       | see below                               |
| 4    | Start the app again        | scale backend to 2, worker to 1         |
| 5    | Check the ClickHouse sync  | backend logs show "[clickhouse] synced" |

    # 1. Dump from Docker Compose
    docker compose start postgres
    docker exec noteflow-postgres pg_dump -U noteflow -d noteflow --no-owner | gzip > /tmp/noteflow.sql.gz

    # 2. Stop app writes
    kubectl -n noteflow scale deploy/backend deploy/worker --replicas=0

    # 3. Recreate the database and restore
    kubectl -n noteflow exec postgres-0 -- psql -U noteflow -d postgres -c "DROP DATABASE noteflow WITH (FORCE);" -c "CREATE DATABASE noteflow OWNER noteflow;"
    gunzip -c /tmp/noteflow.sql.gz | kubectl -n noteflow exec -i postgres-0 -- psql -q -U noteflow -d noteflow

    # 4. Start again (the HPA takes over the backend count)
    kubectl -n noteflow scale deploy/backend --replicas=2
    kubectl -n noteflow scale deploy/worker --replicas=1

    # 5. Backend copies every note into ClickHouse on start
    kubectl -n noteflow logs deploy/backend | grep '\[clickhouse\]'

Existing dumps are also in backups/ (gunzip -c backups/<file>.sql.gz | ...).


17. Day-2 Operations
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

The frontend works the same way (noteflow-frontend:1.1.1, k8s/frontend/).
Pods read the ConfigMap only at start: after changing configmap.yaml, apply
it and restart the Deployments that use it.

Observe:

| Task                | Command                                                       |
|---------------------|---------------------------------------------------------------|
| All resources       | kubectl -n noteflow get pods,svc,pvc,ingress,hpa,pdb          |
| Logs (all replicas) | kubectl -n noteflow logs -l app.kubernetes.io/name=backend -f |
| Events              | kubectl -n noteflow get events --sort-by=.lastTimestamp       |
| Caddy logs          | kubectl -n caddy-system logs deploy/caddy-ingress-controller  |
| Strimzi logs        | kubectl -n strimzi logs deploy/strimzi-cluster-operator       |
| Resource usage      | kubectl top pods -n noteflow (needs metrics-server)           |

Data:

| Task            | Command                                                                                          |
|-----------------|--------------------------------------------------------------------------------------------------|
| psql shell      | kubectl -n noteflow exec -it postgres-0 -- psql -U noteflow -d noteflow                          |
| Local DB tool   | kubectl -n noteflow port-forward svc/postgres 5432:5432                                          |
| ClickHouse HTTP | kubectl -n noteflow port-forward svc/clickhouse 8123:8123                                        |
| Redis CLI       | kubectl -n noteflow exec -it redis-0 -- sh -c 'redis-cli -a "$REDIS_PASSWORD" --no-auth-warning' |
| Kafka topics    | kubectl -n noteflow-kafka exec noteflow-kafka-dual-role-0 -- bin/kafka-topics.sh --bootstrap-server localhost:9092 --list |
| Backup now      | kubectl -n noteflow create job --from=cronjob/postgres-backup backup-now                         |

Cluster lifecycle:

| Task               | Command                      |
|--------------------|------------------------------|
| Pause the cluster  | docker stop k8-control-plane |
| Resume the cluster | docker start k8-control-plane |


18. Best Practices Applied
--------------------------

| Practice                    | How it is applied here                                                     |
|-----------------------------|----------------------------------------------------------------------------|
| Declarative config          | Everything is YAML in k8s/, applied with kubectl; Helm only for operators  |
| Immutable image tags        | 1.0.0, 1.1.0, ... never latest                                             |
| Least privilege             | Restricted PSA, non-root, read-only root FS, no capabilities, no SA token  |
| Secrets out of Git          | secrets.yaml is local only (.gitignore); template in secrets.yaml.example  |
| Config vs. secrets          | Non-secret settings in the ConfigMap, passwords in the Secret              |
| Right workload type         | Deployments for stateless apps, StatefulSets for data, operator for Kafka  |
| Health checks               | Startup + readiness (/health, checks DB) + liveness (/livez, process only) |
| Resource management         | Requests and limits on every container, LimitRange, ResourceQuota          |
| Availability                | HPAs, PDBs, maxUnavailable 0 rollouts, preStop drain, topology spread      |
| Drain-safe PDBs             | minAvailable 1 only with 2+ replicas; maxUnavailable 1 for single pods     |
| Network segmentation        | Default-deny ingress with explicit allow rules; Kafka limited to 2 apps    |
| Encryption in transit       | HTTPS at the Caddy ingress (in-cluster traffic is plain, kept internal)    |
| Data protection             | PVC Retain policy, Strimzi deleteClaim false, nightly pg_dump              |
| Operators for complex state | Strimzi handles Kafka config, rolling restarts and topics                  |
| Namespace isolation         | noteflow (app), noteflow-kafka, strimzi, caddy-system                      |


19. Troubleshooting
-------------------

Cluster:

| Symptom                                            | Cause                   | Fix                                                  |
|----------------------------------------------------|-------------------------|------------------------------------------------------|
| kube-proxy CrashLoopBackOff, "too many open files" | inotify limit reached   | Raise the limits (Step 0), then recreate the cluster |
| PVCs stay Pending                                  | Provisioner not running | kubectl -n local-path-storage get pods               |
| postgres-backups PVC Pending                       | No backup has run yet   | Normal; run a backup job to bind it                  |
| HPA shows <unknown>                                | metrics-server missing  | Install it (Step 2)                                  |
| A pod connects to 103.180.115.15                   | Company DNS wildcard    | Use short or <svc>.<ns>.svc names, or ndots:1        |

Pods:

| Symptom                              | Cause                      | Fix                                                     |
|--------------------------------------|----------------------------|---------------------------------------------------------|
| ErrImageNeverPull / ImagePullBackOff | Image not loaded into kind | kind load docker-image <image>:<tag> --name k8          |
| Old code after a rebuild             | Same tag reused            | Build with a new tag, kind load it, change image:       |
| secret "noteflow-secrets" not found  | Step 4 skipped             | Apply k8s/secrets.yaml; pods recover by themselves      |
| violates PodSecurity "restricted"    | securityContext removed    | Restore runAsNonRoot, seccompProfile, drop ALL          |
| OOMKilled                            | Memory limit too small     | Raise the limit in the manifest and apply again         |
| Backend stuck in Init:0/1            | Postgres not ready         | kubectl -n noteflow logs postgres-0                     |
| Worker stuck in Init:0/1             | No ready backend           | Check the backend first                                 |
| CrashLoopBackOff                     | App error                  | kubectl -n noteflow logs <pod> --previous               |
| ClickHouse crash, SAXParseException  | YAML content in a .xml file | Key, mountPath and subPath must all end in .yaml       |

Kafka:

| Symptom                        | Cause                                  | Fix                                                     |
|--------------------------------|----------------------------------------|---------------------------------------------------------|
| Kafka never Ready              | Low memory, or operator not watching   | kubectl -n strimzi logs deploy/strimzi-cluster-operator |
| no matches for kind "Kafka"    | Strimzi not installed                  | Install the operator first (Step 6a)                    |
| KafkaTopic / node pool ignored | strimzi.io/cluster label is wrong      | Must equal the Kafka name: noteflow-kafka               |
| Imports fail with 503          | Backend cannot reach Kafka             | Check KAFKA_BOOTSTRAP, then restart backend and worker  |

Access:

| Symptom                          | Cause                             | Fix                                                            |
|----------------------------------|-----------------------------------|----------------------------------------------------------------|
| Helm: externalTrafficPolicy invalid | Chart bug                      | service.externalTrafficPolicy: null in values.yaml; helm uninstall, install again |
| Connection refused on :443       | No 80/443 mapping, or Caddy down  | docker port k8-control-plane; kubectl -n caddy-system get pods |
| Browser certificate warning      | Caddy root CA not trusted         | Import caddy-root.crt (Step 10e), restart the browser          |
| 404 from Caddy                   | Ingress host does not match URL   | kubectl -n noteflow get ingress noteflow                       |
| 502 or 403 from Caddy            | DNS patch missing                 | Re-run the patch in Step 10b; Ingress ports must be numbers    |
| TLS error "internal error"       | Host listed under tls: in Ingress | Remove the tls: section (Step 10c)                             |
| Caddy rollout hangs              | Old pod holds ports 80/443        | Re-run the patch in Step 10b (Recreate strategy)               |
| Analytics say "source: postgres" | ClickHouse down or not synced     | kubectl -n noteflow get pod clickhouse-0, check backend logs   |


20. Clean Up
------------

| Level         | What it removes                                | Data lost? |
|---------------|------------------------------------------------|------------|
| App only      | NoteFlow workloads; operators and cluster stay | No         |
| App + data    | Also deletes the PVCs                          | Yes        |
| Operators     | Strimzi, Caddy, metrics-server                 | No         |
| Whole cluster | Everything in kind                             | Yes        |

App only (PVCs are kept by design: the StatefulSets use the PVC retention
policy Retain, and Strimzi has deleteClaim: false):

    kubectl delete -f k8s/frontend/ -f k8s/worker/ -f k8s/backend/ -f k8s/kafka/ \
      -f k8s/clickhouse/ -f k8s/redis/ -f k8s/postgres/

Exception: the postgres-backups PVC is written in k8s/postgres/backup-cronjob.yaml,
so this command deletes it (and the backup files). Copy backups out first.

Do NOT run "kubectl delete -f k8s/namespace.yaml" (or "kubectl delete -f
k8s/ -R") unless you want the data gone: deleting a namespace deletes every
PVC in it, and kind's storage then deletes the volume.

Also delete the data:

    kubectl -n noteflow delete pvc --all
    kubectl -n noteflow-kafka delete pvc --all

Operators:

    helm -n caddy-system uninstall caddy-ingress-controller
    helm -n strimzi uninstall strimzi
    helm -n kube-system uninstall metrics-server

Whole cluster:

    kind delete cluster --name k8


21. Moving to a Real Cluster
----------------------------

The same k8s/ manifests deploy to GKE, EKS or AKS, with these changes:

| Topic          | Local kind (this guide)          | Real cluster                                                 |
|----------------|----------------------------------|--------------------------------------------------------------|
| Images         | kind load                        | Push to a registry; set the full image name in image:        |
| Ingress        | Caddy on host ports 80/443       | minikube: false, loadBalancer.enabled: true, 2 replicas      |
| Caddy patch    | ndots:1 + Recreate (company DNS) | Usually not needed                                           |
| TLS            | Caddy local CA (automatic)       | Let's Encrypt: real host + controller ACME email (automatic) |
| Storage        | kind "standard" (local-path)     | Cloud SSD class with snapshots (storageClassName)            |
| metrics-server | --kubelet-insecure-tls           | Default install (often preinstalled)                         |
| Kafka          | 1 pod, replication factor 1      | 3 pods on 3 nodes/zones, replication 3, min ISR 2, TLS + auth |
| Backups        | Kept inside the cluster          | Copy off-cluster; consider CloudNativePG or managed DB       |
| Secrets        | k8s/secrets.yaml                 | Vault, cloud KMS or External Secrets                         |
