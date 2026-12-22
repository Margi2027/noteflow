# NoteFlow on Kubernetes: How It Is Deployed, and Why

This guide explains how NoteFlow was deployed on Kubernetes, step by step from
an empty machine, and what every file under `k8s/` does. It also answers the
"why" questions: why labels look the way they do, why some Services set
`clusterIP: None`, why there are NetworkPolicies, how the backup CronJob works,
and how Kafka is run.

Part 1 covers the concepts used everywhere. Part 2 is the deployment, in order.
Part 3 explains each component file by file. Part 4 lists the commands for
checking and fixing things.

---

## Table of contents

- [Part 1: Concepts you need first](#part-1-concepts-you-need-first)
  - [1.1 The big picture](#11-the-big-picture)
  - [1.2 One file can hold many resources (`---`)](#12-one-file-can-hold-many-resources----)
  - [1.3 Labels: why `app.kubernetes.io/name` and `part-of`](#13-labels-why-appkubernetesioname-and-part-of)
  - [1.4 Deployment or StatefulSet](#14-deployment-or-statefulset)
  - [1.5 Services: normal (ClusterIP) and headless (`clusterIP: None`)](#15-services-normal-clusterip-and-headless-clusterip-none)
  - [1.6 NetworkPolicy: why we need it](#16-networkpolicy-why-we-need-it)
  - [1.7 ConfigMap and Secret](#17-configmap-and-secret)
  - [1.8 Probes: startup, readiness and liveness](#18-probes-startup-readiness-and-liveness)
  - [1.9 Security settings repeated in every pod](#19-security-settings-repeated-in-every-pod)
  - [1.10 Resources, HPA and PDB](#110-resources-hpa-and-pdb)
- [Part 2: Deploying, step by step](#part-2-deploying-step-by-step)
- [Part 3: Each component explained](#part-3-each-component-explained)
  - [3.1 namespace.yaml](#31-namespaceyaml)
  - [3.2 configmap.yaml and secrets](#32-configmapyaml-and-secrets)
  - [3.3 network-policies.yaml](#33-network-policiesyaml)
  - [3.4 PostgreSQL](#34-postgresql)
  - [3.5 PostgreSQL backup CronJob](#35-postgresql-backup-cronjob)
  - [3.6 Redis](#36-redis)
  - [3.7 ClickHouse](#37-clickhouse)
  - [3.8 Kafka (Strimzi)](#38-kafka-strimzi)
  - [3.9 Backend](#39-backend)
  - [3.10 Worker](#310-worker)
  - [3.11 Frontend](#311-frontend)
  - [3.12 Ingress (Caddy)](#312-ingress-caddy)
- [Part 4: Checking and troubleshooting](#part-4-checking-and-troubleshooting)
- [Quick answers to your questions](#quick-answers-to-your-questions)

---

# Part 1: Concepts you need first

## 1.1 The big picture

```
                       Browser
                          |
                 https://noteflow.localhost
                          |
            +-------------v--------------+   namespace: caddy-system
            |  Caddy ingress controller  |
            +------+--------------+------+
                   | /api /docs   | everything else
                   v              v
             +-----------+   +-----------+   namespace: noteflow
             |  backend  |   | frontend  |   (Deployments, 2..6 pods / 2..4 pods)
             +-----+-----+   +-----------+
                   |
     +-------------+--------------+------------------+
     v             v              v                  v
 +--------+    +-------+    +------------+    +-------------+
 |postgres|    | redis |    | clickhouse |    |    Kafka    |  (3 pods, run by Strimzi)
 +--------+    +-------+    +------------+    +------+------+
  source of     cache,       analytics             | topic noteflow.imports
  truth         rate limit   copy of notes          v
     ^                                         +---------+
     |  nightly pg_dump                        | worker  |  (consumes import jobs,
 +------------------+                          +---------+   writes to postgres)
 | postgres-backup  |  CronJob
 +------------------+
```

| Component  | Kind of resource                   | Why that kind                                  |
|------------|------------------------------------|------------------------------------------------|
| PostgreSQL | StatefulSet + PVC                  | Stores data: needs its own permanent disk      |
| Redis      | StatefulSet + PVC                  | Keeps its append-only file across restarts     |
| ClickHouse | StatefulSet + PVC                  | Stores the analytics copy                      |
| Kafka      | Strimzi custom resources           | The Strimzi operator creates and runs the pods |
| Backend    | Deployment + HPA + PDB             | Stateless: any pod can serve any request       |
| Worker     | Deployment + PDB                   | Stateless consumer; nothing connects to it     |
| Frontend   | Deployment + HPA + PDB             | Static files served by nginx                   |
| Backup     | CronJob + PVC                      | Runs once a night, then stops                  |
| Ingress    | Ingress (Caddy)                    | The single public entry point, with HTTPS      |

Three namespaces are involved:

| Namespace      | What runs there                 | Installed with |
|----------------|---------------------------------|----------------|
| `noteflow`     | Everything of the application   | `kubectl apply`|
| `strimzi`      | The Strimzi operator (Kafka)    | Helm           |
| `caddy-system` | The Caddy ingress controller    | Helm           |
| `kube-system`  | metrics-server (for the HPAs)   | Helm           |

## 1.2 One file can hold many resources (`---`)

A YAML file can contain several Kubernetes resources separated by a line with
three dashes:

```yaml
apiVersion: v1
kind: Service
metadata: { name: redis }
...
---
apiVersion: v1
kind: Service
metadata: { name: redis-headless }
...
```

`kubectl apply -f file.yaml` creates all of them. Kubernetes does not care how
you split resources between files: one resource per file or ten per file give
exactly the same result in the cluster.

**Can the headless Service go in its own file? Yes.** For example:

```
k8s/redis/
  service.yaml            <- only the normal "redis" Service
  service-headless.yaml   <- only "redis-headless"
  statefulset.yaml
```

`kubectl apply -f k8s/redis/` applies every `.yaml` in the folder, so nothing
else changes. The same goes for NetworkPolicies: instead of one
`network-policies.yaml`, you could put each component's policy in its folder
(`k8s/redis/networkpolicy.yaml`, `k8s/postgres/networkpolicy.yaml`, ...).

How this repo chose to group things:

| Grouping                                       | Reason                                                        |
|------------------------------------------------|---------------------------------------------------------------|
| Both Services of a store in one `service.yaml` | They always belong together and change together               |
| ServiceAccount + ConfigMap + StatefulSet together | Everything the pod needs is in one place                   |
| All NetworkPolicies in one file                | You can read the whole "who may talk to whom" map at once     |

Both styles are fine. Per-component files are handy when different people own
different components; one file is easier to review as a whole. Pick one style
and keep it consistent.

## 1.3 Labels: why `app.kubernetes.io/name` and `part-of`

```yaml
labels:
  app.kubernetes.io/name: redis
  app.kubernetes.io/component: cache
  app.kubernetes.io/part-of: noteflow
```

A label is a key/value tag on a resource. Labels do two jobs:

1. **Selecting.** Services, NetworkPolicies and PDBs do not point to pods by
   name. They pick pods "by label". The `redis` Service sends traffic to every
   pod that has `app.kubernetes.io/name: redis`.
2. **Finding and grouping.** You (and tools) filter on them:
   `kubectl get pods -l app.kubernetes.io/part-of=noteflow`.

These key names are the **Kubernetes recommended labels**
(`app.kubernetes.io/...`), an official convention that Helm, dashboards
(Lens, k9s, the Kubernetes dashboard) and monitoring tools understand. You
could write `app: redis` and it would work the same way; the recommended names
avoid clashes with labels other tools add and make the meaning clear to anyone
reading.

| Label                         | Meaning                           | Example values                             |
|-------------------------------|-----------------------------------|--------------------------------------------|
| `app.kubernetes.io/name`      | Which application this pod is     | `redis`, `backend`, `postgres`             |
| `app.kubernetes.io/component` | Its role in the architecture      | `cache`, `database`, `api`, `web`, `worker`|
| `app.kubernetes.io/part-of`   | The larger system it belongs to   | `noteflow` (on everything)                 |

Where each label is actually used here:

| Used by                                 | Label it matches on                                        |
|-----------------------------------------|------------------------------------------------------------|
| Service `selector`                      | `app.kubernetes.io/name`                                   |
| StatefulSet / Deployment `selector`     | `app.kubernetes.io/name`                                   |
| NetworkPolicy `podSelector` / `from`    | `app.kubernetes.io/name`                                   |
| PodDisruptionBudget `selector`          | `app.kubernetes.io/name`                                   |
| topologySpreadConstraints               | `app.kubernetes.io/name`                                   |
| You, with `kubectl -l`                  | any, e.g. `part-of=noteflow` to see the whole app at once  |

`component` and `part-of` are informational: nothing breaks without them, but
they make `kubectl get` and dashboards readable.

**Why do labels appear twice in a StatefulSet or Deployment?**

```yaml
kind: StatefulSet
metadata:
  labels: {...}            # (1) labels on the StatefulSet object itself
spec:
  selector:
    matchLabels:
      app.kubernetes.io/name: redis   # (2) "the pods I own are the ones with this label"
  template:
    metadata:
      labels: {...}        # (3) labels put on every pod it creates
```

- (1) tags the StatefulSet itself (for `kubectl get sts -l ...`).
- (3) is what lands on the pods. Services and NetworkPolicies look at these.
- (2) must match (3), otherwise Kubernetes rejects the object.

The `selector` (2) **cannot be changed** after creation. That is why it uses
only `name`, a label that never changes. If it also contained a version, you
could never upgrade without deleting the StatefulSet.

## 1.4 Deployment or StatefulSet

| Question                                 | Deployment (backend, worker, frontend) | StatefulSet (postgres, redis, clickhouse) |
|------------------------------------------|-----------------------------------------|--------------------------------------------|
| Pod names                                | Random: `backend-7f9c...-x2k4p`         | Fixed: `postgres-0`, `postgres-1`, ...     |
| Disk                                     | None, or shared                         | Each pod gets its **own** PVC from `volumeClaimTemplates` (`data-postgres-0`) |
| If a pod is recreated                    | New name, new IP, no data               | Same name, same disk, same DNS name        |
| Start/stop order                         | All at once                             | One by one, in order (0, 1, 2...)          |
| Needs a headless Service                 | No                                      | Yes (`serviceName:`)                       |

A database must find its own data again after a restart. A StatefulSet
guarantees that `postgres-0` always gets the volume `data-postgres-0` back.

`persistentVolumeClaimRetentionPolicy: Retain` (in all three StatefulSets)
means: even if you delete the StatefulSet or scale it down, the PVC and its
data are kept. You have to delete the PVC by hand to lose the data.

## 1.5 Services: normal (ClusterIP) and headless (`clusterIP: None`)

Pods come and go and their IP addresses change. A **Service** gives a stable
name in front of a group of pods (picked by label).

Each store has **two** Services:

```yaml
# 1) Normal Service: what the app uses
kind: Service
metadata: { name: redis }
spec:
  type: ClusterIP
  selector: { app.kubernetes.io/name: redis }
  ports: [{ name: redis, port: 6379, targetPort: redis }]
---
# 2) Headless Service: for the StatefulSet
kind: Service
metadata: { name: redis-headless }
spec:
  clusterIP: None
  publishNotReadyAddresses: true
  selector: { app.kubernetes.io/name: redis }
  ports: [{ name: redis, port: 6379, targetPort: redis }]
```

**What the normal (ClusterIP) Service does.** Kubernetes gives it one virtual
IP (for example `10.96.45.12`). The DNS name `redis` resolves to that IP, and
kube-proxy forwards each connection to one of the **ready** pods behind it.
The client never knows which pod it reached. Backend and worker use this one:
`REDIS_HOST: "redis"`.

**What `clusterIP: None` (headless) changes.** No virtual IP is created and
nothing load-balances. Instead DNS answers with the pod IPs directly, and
every pod gets its **own DNS name**:

```
redis-0.redis-headless.noteflow.svc.cluster.local  ->  IP of pod redis-0
```

You can see the difference from inside the cluster:

```bash
kubectl -n noteflow run dns-test --rm -it --image=busybox:1.37 --restart=Never -- sh
nslookup redis                    # one address: the Service's virtual IP
nslookup redis-headless           # the pod IP(s) directly
nslookup redis-0.redis-headless   # exactly the pod redis-0
```

**Why does a StatefulSet need the headless Service?** The StatefulSet field
`serviceName: redis-headless` tells Kubernetes which Service creates those
per-pod DNS names. That fixed address is the whole point of a StatefulSet:
when databases replicate, each member must reach a *specific* other member
("the primary is `postgres-0`"), not a random one. A load-balancing IP cannot
do that, because it picks a pod at random.

**Honest note for this setup:** each store runs with `replicas: 1`, so today
the app only uses the normal Service and the headless one is mostly
convention. It costs nothing (no IP, no proxy rules), it is what
`serviceName` expects, and it is already in place the day you add replicas
(Redis replicas/Sentinel, a Postgres standby, a ClickHouse cluster).

**`publishNotReadyAddresses: true`.** Normally DNS lists only ready pods.
Members of a database cluster need to find each other *while starting up*,
before any of them is ready, so the headless Service publishes their names
right away. The normal Service does not have this flag, so app traffic only
goes to ready pods.

**`targetPort: redis` (a name, not a number).** It points to the container
port named `redis` in the pod (`containerPort: 6379`, `name: redis`). If the
port number ever changes, you change it only in the pod.

| | Normal Service (`redis`) | Headless Service (`redis-headless`) |
|---|---|---|
| `clusterIP` | auto-assigned virtual IP | `None` |
| DNS `redis` returns | the virtual IP | the pod IPs |
| Per-pod DNS names | no | yes (`redis-0.redis-headless`) |
| Load balancing | yes (kube-proxy) | no (client connects straight to a pod) |
| Includes not-ready pods | no | yes (`publishNotReadyAddresses`) |
| Used by | backend, worker, backup job | the StatefulSet (`serviceName`) |

Services that are only normal: `backend`, `frontend` (Deployments do not need
stable per-pod names). The worker has **no** Service, because nothing
connects to it: it only connects out to Kafka.

## 1.6 NetworkPolicy: why we need it

**The problem.** By default, every pod in a Kubernetes cluster can connect to
every other pod, in any namespace. If someone found a hole in the frontend
(nginx), they could connect straight to PostgreSQL on 5432 and try passwords.
Nothing in a default cluster stops that.

**The fix: deny everything, then allow only what is needed** (often called
"zero trust"). `k8s/network-policies.yaml` does exactly that:

```
1. default-deny-ingress        no pod in "noteflow" accepts any incoming connection
2. allow-ingress-controller    caddy-system      -> frontend:8080, backend:8000
3. allow-to-backend            frontend, worker  -> backend:8000
4. allow-to-postgres           backend, worker, postgres-backup -> postgres:5432
5. allow-to-redis              backend, worker   -> redis:6379
6. allow-to-clickhouse         backend, worker   -> clickhouse:8123
   (generated by Strimzi)      backend, worker   -> kafka:9092
```

Result: the frontend can reach **only** the backend. It can no longer reach
PostgreSQL, Redis, ClickHouse or Kafka, even if it is taken over.

How to read one policy:

```yaml
kind: NetworkPolicy
metadata:
  name: allow-to-redis
spec:
  podSelector:                       # WHICH pods this protects: the Redis pod
    matchLabels:
      app.kubernetes.io/name: redis
  policyTypes: ["Ingress"]           # it controls incoming traffic
  ingress:
    - from:                          # WHO may connect: pods whose name label is
        - podSelector:               # backend or worker
            matchExpressions:
              - key: app.kubernetes.io/name
                operator: In
                values: ["backend", "worker"]
      ports:
        - port: 6379                 # and only on this port
```

Things to know:

- **Policies add up.** A pod is denied everything by `default-deny-ingress`;
  every other policy that selects it opens one more door.
- **They work through labels.** This is the second reason labels matter: if a
  pod had a typo in `app.kubernetes.io/name`, its traffic would be blocked.
- **`podSelector` in `from`** only matches pods in the same namespace.
  **`namespaceSelector`** matches whole namespaces; `allow-ingress-controller`
  uses `kubernetes.io/metadata.name: caddy-system`, a label Kubernetes adds to
  every namespace automatically. That is why Caddy must be installed in
  exactly the namespace `caddy-system`.
- **Only incoming traffic is limited** (`policyTypes: ["Ingress"]`). Pods can
  still connect out (DNS, image pulls, Let's Encrypt). Limiting outgoing
  traffic would need extra Egress policies.
- **The network plugin (CNI) must enforce them.** kind's default network
  (kindnet, kind 0.24 and later), Calico and Cilium do. On a plugin that does
  not, the policies are accepted and silently ignored.
- **Kafka** gets its policy from Strimzi: the `networkPolicyPeers` field in
  `kafka.yaml` becomes a NetworkPolicy that allows only backend and worker on
  port 9092. Strimzi also creates policies for traffic between its own pods.

Test it (should time out from the frontend, succeed from the backend):

```bash
kubectl -n noteflow exec deploy/frontend -- sh -c 'nc -z -w 3 postgres 5432 && echo OPEN || echo BLOCKED'
kubectl -n noteflow exec deploy/backend  -- python -c "import socket; socket.create_connection(('postgres',5432),3); print('OPEN')"
```

## 1.7 ConfigMap and Secret

| | ConfigMap `noteflow-config` | Secret `noteflow-secrets` |
|---|---|---|
| Holds | Host names, DB names, user names, flags | Passwords, JWT secret |
| File | `k8s/configmap.yaml` (safe to commit) | `k8s/secrets.yaml` (never commit) |
| Read by pods with | `envFrom: configMapRef` or `configMapKeyRef` | `secretKeyRef` |

The backend and worker load the whole ConfigMap as environment variables:

```yaml
envFrom:
  - configMapRef: { name: noteflow-config }   # POSTGRES_USER, POSTGRES_HOST, ...
env:
  - name: POSTGRES_PASSWORD
    valueFrom: { secretKeyRef: { name: noteflow-secrets, key: POSTGRES_PASSWORD } }
  - name: DATABASE_URL
    value: "postgresql+psycopg://$(POSTGRES_USER):$(POSTGRES_PASSWORD)@$(POSTGRES_HOST):5432/$(POSTGRES_DB)"
```

`$(NAME)` is filled in by Kubernetes from variables defined earlier (the
ConfigMap ones and `POSTGRES_PASSWORD`). That builds the full connection URL
without ever writing the password in a file. Passwords are hex
(`openssl rand -hex 24`) because they go inside URLs, where characters like
`@`, `/` or `:` would break parsing.

The Kafka password is different: Strimzi **generates** it into a Secret named
`noteflow-app` (see 3.8).

## 1.8 Probes: startup, readiness and liveness

Kubernetes checks every container with up to three probes:

| Probe     | Question it asks                     | If it fails                                     |
|-----------|--------------------------------------|-------------------------------------------------|
| startup   | "Has it finished starting?"          | Keep waiting (other probes are paused); after `failureThreshold` x `periodSeconds`, restart |
| readiness | "Can it take traffic right now?"     | Removed from the Service; **not** restarted     |
| liveness  | "Is it stuck?"                       | Container is restarted                          |

Examples here:

- PostgreSQL: `pg_isready`. Startup allows 60 x 5 s = 5 minutes for first
  initialisation or crash recovery.
- Redis: `redis-cli ping` must answer `PONG`.
- ClickHouse: `GET /ping`.
- Backend: readiness = `/health` (can reach PostgreSQL); liveness = `/livez`
  (the process answers). Liveness deliberately does **not** check the
  database: if PostgreSQL goes down, the backend pods become unready, but they
  are not restarted in a loop for something they cannot fix.
- Worker: no HTTP server, so liveness checks that a heartbeat file was
  touched in the last 120 seconds.

## 1.9 Security settings repeated in every pod

The namespace enforces the **restricted** Pod Security Standard (see 3.1), so
every pod must have these settings or it is refused:

```yaml
spec:
  automountServiceAccountToken: false  # no Kubernetes API token inside the pod
  securityContext:                     # pod level
    runAsNonRoot: true                 # never root
    runAsUser: 999                     # the user that exists in that image
    fsGroup: 999                       # volumes are writable by that group
    fsGroupChangePolicy: OnRootMismatch  # only fix permissions if needed (fast restarts)
    seccompProfile: { type: RuntimeDefault }  # block dangerous system calls
  containers:
    - securityContext:                 # container level
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true   # the image's files cannot be modified
        capabilities: { drop: ["ALL"] }
```

Because the root filesystem is read-only, every place a program must write to
gets its own volume: `/tmp`, `/data`, `/var/run/postgresql`, and so on. Those
are the `emptyDir` volumes you see in the manifests (temporary space that
lives as long as the pod).

Each component also has its own **ServiceAccount** with the token turned off.
The app never talks to the Kubernetes API, so a stolen pod has no API
credentials to abuse.

## 1.10 Resources, HPA and PDB

**Requests and limits.**

```yaml
resources:
  requests: { cpu: 250m, memory: 512Mi }   # reserved; used to place the pod on a node
  limits:   { memory: 1536Mi }             # hard cap; going over = the pod is killed (OOM)
```

`250m` = a quarter of a CPU. Databases have no CPU limit on purpose: a CPU
limit throttles the process even when the node is idle, which makes queries
slow at random.

**HorizontalPodAutoscaler (HPA)**: backend (2 to 6 pods) and frontend (2 to 4)
add pods when average CPU passes 70 %. That is why their Deployments have no
`replicas:` field (otherwise every `kubectl apply` would reset the count the
HPA chose). Needs **metrics-server**.

**PodDisruptionBudget (PDB)**: `minAvailable: 1` means that when a node is
drained for maintenance, Kubernetes never evicts the last running pod of
backend, worker or frontend.

**topologySpreadConstraints** ask the scheduler to put replicas on different
nodes and zones, so one failed machine does not take them all.
`ScheduleAnyway` means "prefer, but still run if impossible" (kind has one
node).

---

# Part 2: Deploying, step by step

Run every command from the project root (`noteflow-new/`).

**The order follows the dependencies:**

```
cluster -> metrics-server -> images
   -> namespace, config, secrets, network policies
   -> Strimzi operator -> Kafka (creates Secret noteflow-app)
   -> postgres, redis, clickhouse
   -> backend (needs postgres + Secret noteflow-app)
   -> worker  (needs a ready backend + Kafka)
   -> frontend -> Caddy -> ingress
```

> Difference from `KUBERNETES.md`: there, the backend is deployed before
> Kafka, so it needs a temporary placeholder Secret `noteflow-app`. Installing
> Kafka first, as below, removes that workaround. Both orders end in the same
> state.

### Step 0: Tools on your machine

```bash
docker version && kind version && kubectl version --client && helm version
```

### Step 1: Create the kind cluster

kind runs a Kubernetes cluster inside Docker containers. Save this as
`kind-cluster.yaml` in the project root (outside `k8s/`, so it is never
applied by mistake):

```yaml
kind: Cluster
apiVersion: kind.x-k8s.io/v1alpha4
name: k8
nodes:
  - role: control-plane
    labels:
      ingress-ready: "true"          # Caddy will run on this node
    extraPortMappings:               # ports 80/443 of your machine -> the node
      - containerPort: 80
        hostPort: 80
        listenAddress: "127.0.0.1"
      - containerPort: 443
        hostPort: 443
        listenAddress: "127.0.0.1"
```

```bash
kind create cluster --config kind-cluster.yaml --wait 120s
kubectl config current-context        # must print: kind-k8
kubectl get nodes                     # k8-control-plane  Ready
kubectl get storageclass              # "standard" (default): creates disks for PVCs
```

The port mapping is why `https://noteflow.localhost` works later without
`port-forward`. It can only be set when the cluster is created.

### Step 2: metrics-server (for the HPAs)

```bash
helm repo add metrics-server https://kubernetes-sigs.github.io/metrics-server/
helm repo update
helm install metrics-server metrics-server/metrics-server -n kube-system --set args={--kubelet-insecure-tls}
kubectl -n kube-system rollout status deploy/metrics-server
kubectl top nodes                     # works = metrics available
```

`--kubelet-insecure-tls` is needed only on kind (its kubelet certificates are
self-signed). Without metrics-server, `kubectl get hpa` shows `<unknown>`.

### Step 3: Build the images and load them into kind

```bash
docker build -t noteflow-backend:1.0.0  backend
docker build -t noteflow-frontend:1.0.0 frontend
kind load docker-image noteflow-backend:1.0.0  --name k8
kind load docker-image noteflow-frontend:1.0.0 --name k8
```

kind's node cannot see your local Docker images, so `kind load` copies them in.
`imagePullPolicy: IfNotPresent` in the manifests then uses the loaded copy.
The worker uses the same backend image with a different command.

Use a new tag (`1.0.1`, ...) for every release: an unchanged tag means
Kubernetes thinks nothing changed and does not roll out.

### Step 4: Namespace, configuration, secrets, network policies

```bash
kubectl apply -f k8s/namespace.yaml
kubectl apply -f k8s/configmap.yaml
kubectl apply -f k8s/network-policies.yaml

kubectl -n noteflow create secret generic noteflow-secrets \
  --from-literal=POSTGRES_PASSWORD="$(openssl rand -hex 24)" \
  --from-literal=REDIS_PASSWORD="$(openssl rand -hex 24)" \
  --from-literal=CLICKHOUSE_PASSWORD="$(openssl rand -hex 24)" \
  --from-literal=JWT_SECRET="$(openssl rand -hex 32)" \
  --from-literal=ADMIN_PASSWORD='ChooseAStrongPassword!'
# or: copy k8s/secrets.yaml.example to k8s/secrets.yaml, fill it, kubectl apply -f k8s/secrets.yaml
```

The namespace goes first because every other resource lives in it.
NetworkPolicies can go in early: they apply to pods as soon as the pods
appear.

### Step 5: Kafka (Strimzi operator, then the cluster)

```bash
# 5a. The operator. It adds the Kafka, KafkaNodePool, KafkaTopic, KafkaUser types.
helm repo add strimzi https://strimzi.io/charts/
helm repo update
helm install strimzi strimzi/strimzi-kafka-operator --version 1.4.0 \
  -n strimzi --create-namespace --set watchNamespaces="{noteflow}"
kubectl -n strimzi rollout status deploy/strimzi-cluster-operator
kubectl get crd | grep strimzi

# 5b. The Kafka cluster, topic and user.
kubectl apply -f k8s/kafka/
kubectl -n noteflow wait kafka/noteflow --for=condition=Ready --timeout=15m
kubectl -n noteflow get kafka,kafkanodepool,kafkatopic,kafkauser
kubectl -n noteflow get secret noteflow-app        # the generated Kafka password
```

The operator must be installed before `k8s/kafka/`: until then Kubernetes does
not know what `kind: Kafka` is and refuses the file
(`no matches for kind "Kafka"`).

### Step 6: PostgreSQL, Redis, ClickHouse

```bash
kubectl apply -f k8s/postgres/
kubectl -n noteflow rollout status statefulset/postgres --timeout=5m
kubectl apply -f k8s/redis/
kubectl -n noteflow rollout status statefulset/redis --timeout=3m
kubectl apply -f k8s/clickhouse/
kubectl -n noteflow rollout status statefulset/clickhouse --timeout=5m
kubectl -n noteflow get pvc           # data-postgres-0, data-redis-0, data-clickhouse-0: Bound
```

`k8s/postgres/` also creates the backup CronJob and its PVC
`postgres-backups`. That PVC stays `Pending` until the first backup runs
(kind creates the disk only when a pod uses it). That is normal.

### Step 7: Backend

```bash
kubectl apply -f k8s/backend/
kubectl -n noteflow rollout status deployment/backend --timeout=6m
kubectl -n noteflow logs deploy/backend --tail=50
```

The init container waits for PostgreSQL. On start the backend creates the
tables and the admin user, then copies all notes into ClickHouse. A Postgres
advisory lock makes the second replica wait for the first, so a slow start of
the second pod is normal.

### Step 8: Worker

```bash
kubectl apply -f k8s/worker/
kubectl -n noteflow rollout status deployment/worker --timeout=5m
kubectl -n noteflow logs deploy/worker --tail=20
```

### Step 9: Frontend, Caddy and the Ingress

```bash
# 9a. Frontend (not the ingress yet)
kubectl apply -f k8s/frontend/configmap.yaml -f k8s/frontend/deployment.yaml -f k8s/frontend/service.yaml
kubectl -n noteflow rollout status deployment/frontend

# 9b. Caddy ingress controller (namespace name must be caddy-system: see NetworkPolicies)
helm repo add caddy https://caddyserver.github.io/ingress/
helm repo update
helm install caddy caddy/caddy-ingress-controller --version 1.3.0 -n caddy-system --create-namespace \
  --set replicaCount=1 --set minikube=true --set loadBalancer.enabled=false \
  --set service.externalTrafficPolicy=null --set-string nodeSelector.ingress-ready=true

# 9c. Two fixes for kind on this network (repeat after every "helm upgrade")
kubectl -n caddy-system patch deploy caddy-caddy-ingress-controller -p \
  '{"spec":{"strategy":{"type":"Recreate","rollingUpdate":null},"template":{"spec":{"dnsConfig":{"options":[{"name":"ndots","value":"1"}]}}}}}'
kubectl -n caddy-system rollout status deploy/caddy-caddy-ingress-controller

# 9d. Ingress
kubectl apply -f k8s/frontend/ingress.yaml
curl -sk https://noteflow.localhost/health
```

| Caddy setting                      | Why                                                                |
|------------------------------------|--------------------------------------------------------------------|
| `replicaCount=1`                   | Ports 80/443 on a node can be held by one pod only                 |
| `minikube=true`                    | Makes the pod open host ports 80/443 on the node                   |
| `loadBalancer.enabled=false`       | kind has no cloud load balancer                                    |
| `nodeSelector.ingress-ready=true`  | Run on the node that has the 80/443 mapping (Step 1 label)         |
| patch: `Recreate`                  | A rolling update hangs: the new pod cannot take 80/443 from the old|
| patch: `ndots 1`                   | The company DNS search domain has a wildcard record; without this, cluster names resolved to an outside IP (502 errors) |

Open `https://noteflow.localhost`. The browser warns about the certificate
until you trust Caddy's local CA (see `KUBERNETES.md`, step 9f).

### Step 10: Check everything

```bash
kubectl -n noteflow get pods,svc,pvc,hpa,pdb,cronjob,ingress,networkpolicy
kubectl get all -n noteflow -l app.kubernetes.io/part-of=noteflow
```

---

# Part 3: Each component explained

## 3.1 namespace.yaml

Three resources:

| Resource | What it does |
|---|---|
| `Namespace noteflow` | A separate area for the whole app. Its labels `pod-security.kubernetes.io/enforce: restricted` make Kubernetes **refuse** any pod that runs as root, keeps Linux capabilities, or lacks seccomp (see 1.9). `audit` and `warn` log and warn about the same. |
| `LimitRange` | Default requests/limits for any container that forgets to set them (100m CPU, 128Mi requested; 512Mi limit; max 4Gi). A safety net. |
| `ResourceQuota` | Ceiling for the whole namespace: 8 CPU and 16Gi memory requested, 20 PVCs, 200Gi of storage. Stops a bad rollout or a runaway HPA from eating the cluster. |

## 3.2 configmap.yaml and secrets

`noteflow-config` holds every non-secret setting:

| Key | Value | Meaning |
|---|---|---|
| `POSTGRES_HOST` | `postgres` | The normal Service name (same namespace, so the short name works) |
| `REDIS_HOST` | `redis` | Same |
| `KAFKA_BOOTSTRAP` | `noteflow-kafka-bootstrap:9092` | Service Strimzi creates: `<cluster>-kafka-bootstrap` |
| `KAFKA_SECURITY_PROTOCOL` / `MECHANISM` | `SASL_PLAINTEXT` / `SCRAM-SHA-512` | Log in with user + password on the 9092 listener |
| `KAFKA_SASL_USERNAME` | `noteflow-app` | Must equal the KafkaUser name in `user.yaml` |
| `CLICKHOUSE_HOST` / `PORT` | `clickhouse` / `8123` | HTTP interface |
| `SEED_DUMMY_DATA` | `false` | Never load demo data in production |
| `WORKER_HEARTBEAT_FILE` | `/tmp/worker-heartbeat` | Used by the worker's liveness probe |

`noteflow-secrets` keys and who reads them:

| Key | Read by |
|---|---|
| `POSTGRES_PASSWORD` | postgres, backend, worker, backup job |
| `REDIS_PASSWORD` | redis, backend, worker |
| `CLICKHOUSE_PASSWORD` | clickhouse, backend, worker |
| `JWT_SECRET` | backend (signs login tokens) |
| `ADMIN_PASSWORD` | backend (creates the first admin) |

`secrets.yaml.example` is named `.example` on purpose: `kubectl apply -f k8s/ -R`
only picks up `*.yaml`, so the placeholder values can never overwrite the real
Secret.

Changing a value in a ConfigMap or Secret does **not** restart pods that read
it as environment variables. Restart them afterwards:
`kubectl -n noteflow rollout restart deploy/backend deploy/worker`.

## 3.3 network-policies.yaml

Covered in 1.6. Summary table of what is allowed (everything else is blocked):

| To | From | Port |
|---|---|---|
| frontend | caddy-system namespace | 8080 |
| backend | caddy-system namespace, frontend, worker | 8000 |
| postgres | backend, worker, postgres-backup | 5432 |
| redis | backend, worker | 6379 |
| clickhouse | backend, worker | 8123 (not 9000) |
| kafka | backend, worker (Strimzi policy) | 9092 |

The frontend is allowed to reach the backend because its nginx can proxy
`/api` itself, which is used when there is no Ingress (port-forward). The
worker reaches the backend only for its startup check.

## 3.4 PostgreSQL

Files: `k8s/postgres/statefulset.yaml`, `service.yaml`, `backup-cronjob.yaml`.

**statefulset.yaml**

| Part | What and why |
|---|---|
| `ServiceAccount postgres` | Own identity, token disabled |
| `serviceName: postgres-headless` | Gives the pod the DNS name `postgres-0.postgres-headless` (1.5) |
| `replicas: 1` | One primary. Real failover needs an operator (CloudNativePG) or a managed database |
| `persistentVolumeClaimRetentionPolicy: Retain` | Data survives deleting the StatefulSet |
| `image: postgres:18-alpine` | Same major version as docker-compose |
| `args: -c max_connections=200 ...` | Tuning: connections for up to 6 backend pods + workers, 256MB shared buffers, log queries slower than 500 ms |
| `env POSTGRES_DB / USER / PASSWORD` | The image's entrypoint creates this database and user on the **first** start (empty disk) only |
| probes | `pg_isready` on 127.0.0.1 |
| `runAsUser: 70` | The `postgres` user in the alpine image |
| `terminationGracePeriodSeconds: 60` | Time to write a clean checkpoint before being killed |
| volume `data` at `/var/lib/postgresql` | The PVC from `volumeClaimTemplates` (20Gi). Postgres 18 keeps its data dir under this path |
| `run`, `tmp` (emptyDir) | Writable places, because the root filesystem is read-only |
| `shm` (emptyDir, `medium: Memory`, 256Mi) | `/dev/shm` is only 64Mi by default, too small for parallel queries |

**service.yaml**: `postgres` (normal, used by the app) and `postgres-headless`
(for the StatefulSet), as explained in 1.5.

## 3.5 PostgreSQL backup CronJob

File: `k8s/postgres/backup-cronjob.yaml`. It contains a PVC and a CronJob.

**How a CronJob works.** A CronJob is a timer. At each scheduled time it
creates a **Job**; the Job creates a **Pod**; the pod runs the script and
exits. Nothing runs between backups.

```
CronJob postgres-backup --(02:30 every day)--> Job postgres-backup-29012345 --> Pod (pg_dump) --> exits
```

**The PVC `postgres-backups` (20Gi).** A separate disk only for dump files,
so backups are not lost if the database disk is. Its label is
`app.kubernetes.io/name: postgres-backup`, and that same label on the job's
pod is what lets `allow-to-postgres` (NetworkPolicy) accept the connection.

**CronJob fields, line by line:**

| Field | Value | Meaning |
|---|---|---|
| `schedule` | `"30 2 * * *"` | Cron format: minute 30, hour 2, every day, every month, every weekday = 02:30 daily |
| `timeZone` | `Etc/UTC` | The schedule is in UTC (02:30 UTC = 08:00 IST) |
| `concurrencyPolicy` | `Forbid` | If yesterday's backup is still running, skip today's instead of running two at once |
| `startingDeadlineSeconds` | `600` | If the controller was down at 02:30, still start up to 10 minutes late; after that, skip |
| `successfulJobsHistoryLimit` / `failedJobsHistoryLimit` | `3` / `3` | Keep the last 3 finished Jobs of each kind so you can read their logs |
| `jobTemplate.spec.backoffLimit` | `2` | Retry a failing backup at most 2 more times |
| `activeDeadlineSeconds` | `3600` | Kill the Job if it runs longer than 1 hour (stuck) |
| `ttlSecondsAfterFinished` | `86400` | Delete the finished Job and its pod after 1 day |
| `restartPolicy` | `OnFailure` | If the container fails, restart it in the same pod (Jobs cannot use `Always`) |
| `runAsUser: 70` | | Same user as the postgres image, so it can write to the volume |

Cron format reminder:

```
 ┌──── minute (0-59)
 │ ┌──── hour (0-23)
 │ │ ┌──── day of month (1-31)
 │ │ │ ┌──── month (1-12)
 │ │ │ │ ┌──── day of week (0-6, Sunday = 0)
 30 2 * * *        -> 02:30 every day
 0 */6 * * *       -> every 6 hours
 0 3 * * 0         -> 03:00 every Sunday
```

**The script:**

```sh
set -eu -o pipefail          # stop on any error, including inside the pipe
file="/backups/noteflow-$(date +%Y%m%d-%H%M%S).sql.gz"
pg_dump -h "$POSTGRES_HOST" -U "$POSTGRES_USER" -d "$POSTGRES_DB" --no-owner | gzip > "$file.tmp"
mv "$file.tmp" "$file"       # rename only when complete: a half-written dump never looks valid
find /backups -name 'noteflow-*.sql.gz' -mtime +7 -delete   # remove dumps older than 7 days
echo "backup written: $file"; ls -lh /backups
```

`pg_dump` reads the password from `PGPASSWORD` (from the Secret).
`--no-owner` makes the dump restorable as any user.

**Using it:**

```bash
# Run a backup now (not waiting for 02:30)
kubectl -n noteflow create job --from=cronjob/postgres-backup backup-now
kubectl -n noteflow logs job/backup-now

# See the schedule and the last run
kubectl -n noteflow get cronjob postgres-backup
kubectl -n noteflow get jobs

# Restore a dump (replace the file name)
kubectl -n noteflow run restore --rm -it --restart=Never --image=postgres:18-alpine \
  --overrides='{"spec":{"securityContext":{"runAsUser":70,"runAsNonRoot":true,"seccompProfile":{"type":"RuntimeDefault"}},
  "containers":[{"name":"restore","image":"postgres:18-alpine","stdin":true,"tty":true,"command":["sh"],
  "securityContext":{"allowPrivilegeEscalation":false,"capabilities":{"drop":["ALL"]}},
  "volumeMounts":[{"name":"b","mountPath":"/backups"}]}],
  "volumes":[{"name":"b","persistentVolumeClaim":{"claimName":"postgres-backups"}}]}}' \
  --labels=app.kubernetes.io/name=postgres-backup
# inside the pod:
#   gunzip -c /backups/noteflow-YYYYMMDD-HHMMSS.sql.gz | psql -h postgres -U noteflow -d noteflow
```

The `restore` pod uses the `postgres-backup` label so the NetworkPolicy lets
it reach PostgreSQL, and the security settings so the namespace accepts it.

The dumps sit on a disk **inside** the cluster. For real disaster recovery,
also copy them off the cluster (object storage such as S3).

## 3.6 Redis

Files: `k8s/redis/statefulset.yaml`, `service.yaml`.

What NoteFlow uses Redis for: cache, login rate limiting, and live progress of
imports.

**statefulset.yaml** has three resources:

1. `ServiceAccount redis` (token off).
2. `ConfigMap redis-config` with `redis.conf`:

   | Setting | Why |
   |---|---|
   | `bind 0.0.0.0`, `protected-mode yes` | Listen on the pod network; with a password set, protected mode still allows remote clients |
   | `dir /data` | Files go to the PVC |
   | `appendonly yes`, `appendfsync everysec` | AOF persistence: every write is logged, flushed to disk every second. Rate-limit counters and import progress survive a restart (at most 1 s lost) |
   | `maxmemory 384mb` | Stay below the 512Mi container limit, or the pod gets killed |
   | `maxmemory-policy allkeys-lru` | When full, remove the least recently used keys instead of failing writes (right for a cache) |
   | `rename-command FLUSHALL ""` etc. | Disable commands that wipe everything; the app never needs them |

3. `StatefulSet redis`:
   - `command: ["redis-server"]`, `args: ["/etc/redis/redis.conf", "--requirepass", "$(REDIS_PASSWORD)"]`:
     start with the config file and the password from the Secret. The
     password is passed as an argument so it never sits in the ConfigMap.
   - The ConfigMap is mounted at `/etc/redis` (read-only).
   - Annotation `noteflow/config-version: "1"`: editing a ConfigMap does not
     restart pods. Bump this number and re-apply; the pod template changes,
     so Kubernetes rolls the pod and Redis reads the new config.
   - `runAsUser: 999` = the `redis` user in the alpine image.
   - PVC `data` 5Gi at `/data`.

**service.yaml**: `redis` (normal) and `redis-headless` (`clusterIP: None`).
Why two, and what `clusterIP: None` does: see 1.5. They could just as well
live in two separate files (1.2).

## 3.7 ClickHouse

Files: `k8s/clickhouse/statefulset.yaml`, `service.yaml`.

ClickHouse holds an **analytics copy** of the notes. PostgreSQL stays the
source of truth: the backend re-syncs ClickHouse on every start, so losing the
ClickHouse disk loses nothing; the PVC only saves a full resync.

| Part | What and why |
|---|---|
| `ConfigMap clickhouse-config` (`noteflow.xml`) | Mounted into `config.d/`, which ClickHouse merges into its main config: log level `warning`, use at most 75 % of memory, 256MB mark cache |
| `subPath: noteflow.xml` | Mounts just that one file, so the rest of `config.d/` from the image stays |
| `env CLICKHOUSE_DB / USER / PASSWORD` | The entrypoint creates database `notes_analytics` and user `analytics_user` on first start |
| `CLICKHOUSE_DEFAULT_ACCESS_MANAGEMENT: "0"` | The app user cannot create users or grants |
| ports `http` 8123, `native` 9000 | The app uses HTTP; native is for `clickhouse-client` |
| `users-d` emptyDir at `users.d/` | The entrypoint writes the app user's file there at start (root filesystem is read-only) |
| `logs`, `tmp` emptyDir | Writable places |
| `runAsUser: 101` | `clickhouse` user in the official image |
| requests 500m / 1Gi, limit 2Gi | ClickHouse is memory hungry; the 75 % setting keeps it under the limit |
| PVC `data` 20Gi | `/var/lib/clickhouse` |

**service.yaml**: `clickhouse` (normal, ports 8123 and 9000) and
`clickhouse-headless`. The NetworkPolicy opens only 8123 to the app, so
native port 9000 is reachable only with `kubectl exec`.

## 3.8 Kafka (Strimzi)

Files: `k8s/kafka/kafka.yaml`, `topic.yaml`, `user.yaml`.

### What Kafka does in NoteFlow

```
user uploads a bulk import
        |
     backend  --produce-->  topic "noteflow.imports" (3 partitions)  --consume-->  worker(s)
                                                                    group "noteflow-import-workers"
                                                                         |
                                                                    writes notes to PostgreSQL,
                                                                    progress to Redis
```

The backend answers the user right away; the slow work happens in the worker.
If a worker dies mid-job, Kafka gives the message to another worker.

### Why an operator instead of writing a StatefulSet

Running Kafka by hand means generating its configuration, certificates, user
accounts, and doing careful one-at-a-time restarts and version upgrades.
**Strimzi** is an *operator*: a program running in the cluster that does this
for you.

How an operator works:

1. Installing Strimzi (Helm) adds new resource **types** to Kubernetes
   (CRDs: `Kafka`, `KafkaNodePool`, `KafkaTopic`, `KafkaUser`).
2. You write *what you want* in those types (`k8s/kafka/*.yaml`).
3. The operator watches them and creates the real objects (pods, Services,
   Secrets, ConfigMaps, certificates, NetworkPolicies, PDB), and keeps fixing
   them to match what you declared.

`--set watchNamespaces="{noteflow}"` tells the operator to look only at the
`noteflow` namespace. The operator itself runs in `strimzi`.

### kafka.yaml, part 1: `KafkaNodePool dual-role`

Describes the Kafka **pods**.

| Field | Value | Meaning |
|---|---|---|
| label `strimzi.io/cluster: noteflow` | | Links this pool to the `Kafka` named `noteflow` |
| `replicas` | 3 | Three Kafka pods: `noteflow-dual-role-0/1/2` |
| `roles` | controller, broker | **KRaft mode**: Kafka manages its own metadata, no ZooKeeper. Each pod is both a *controller* (keeps cluster metadata, elects leaders) and a *broker* (stores messages, serves clients). Large clusters split these into two pools |
| `resources` | 1536Mi request = limit | Kafka needs memory for the Java heap **and** the OS page cache |
| `jvmOptions -Xms/-Xmx` | 768m | Java heap fixed at half the memory; the rest is page cache |
| `storage: jbod`, one volume, 20Gi | | One PVC per pod. `deleteClaim: false` keeps data if the cluster is deleted. `kraftMetadata: shared` stores the KRaft metadata log on the same volume |
| `template.pod / kafkaContainer` securityContext | | Strimzi's pods must also pass the namespace's restricted policy |

### kafka.yaml, part 2: `Kafka noteflow`

Describes the **cluster**.

| Field | Meaning |
|---|---|
| `version: 4.4.0`, `metadataVersion: 4.4-IV2` | Kafka version, and the metadata format version (bumped after an upgrade is confirmed) |
| listener `plain`, port 9092, `tls: false`, `scram-sha-512` | The listener the app uses: unencrypted inside the cluster, but login required (username + password, SCRAM-SHA-512) |
| `networkPolicyPeers` | Only pods labelled `backend` or `worker` may reach 9092; Strimzi creates the NetworkPolicy |
| listener `tls`, port 9093 | Same login, plus encryption, for clients that need it (`SASL_SSL` + the cluster CA) |
| `authorization: simple` | ACLs are enforced: a user can do only what its `KafkaUser` allows |
| `default.replication.factor: 3` | Each message is stored on all 3 pods |
| `min.insync.replicas: 2` | A write succeeds only when 2 copies have it. With 3 pods, any **one** can fail without data loss or downtime |
| `offsets.topic.*` / `transaction.state.log.*` | Same safety for Kafka's internal topics |
| `auto.create.topics.enable: false` | Topics exist only if declared in `topic.yaml`; a typo in the app cannot create a stray topic |
| `template.podDisruptionBudget.maxUnavailable: 1` | During node drains, at most one Kafka pod is down |
| `topologySpreadConstraints` | Prefer the 3 pods on 3 different nodes |
| `entityOperator.topicOperator` | Turns `KafkaTopic` resources into real topics |
| `entityOperator.userOperator` | Turns `KafkaUser` resources into users, ACLs and password Secrets |

### topic.yaml: `KafkaTopic noteflow-imports`

| Field | Value | Meaning |
|---|---|---|
| `metadata.name` | `noteflow-imports` | Kubernetes name (dots are not allowed here) |
| `spec.topicName` | `noteflow.imports` | The real topic name the app uses |
| `partitions` | 3 | Up to 3 workers can consume in parallel (one partition per consumer in a group) |
| `replicas` | 3 | One copy on each Kafka pod |
| `min.insync.replicas` | 2 | Survives losing one pod |
| `retention.ms` | 604800000 | Keep messages 7 days |
| `max.message.bytes` | 10 MiB | One import job per message |

To change partitions or retention, edit the file and `kubectl apply` it; the
Topic Operator updates the real topic. (Partitions can only be increased.)

### user.yaml: `KafkaUser noteflow-app`

| Field | Meaning |
|---|---|
| `authentication: scram-sha-512` | Password login. The User Operator generates the password into Secret **`noteflow-app`**, key `password` |
| ACL on topic `noteflow.imports` | `Describe, Read, Write`: backend produces, worker consumes |
| ACL on group `noteflow-import-workers` | `Read`: lets the worker join the consumer group and commit its progress |

Nothing else is allowed (no other topics, no admin rights). Backend and worker
read the password with:

```yaml
- name: KAFKA_SASL_PASSWORD
  valueFrom: { secretKeyRef: { name: noteflow-app, key: password } }
```

Rotate it: `kubectl -n noteflow delete secret noteflow-app` (Strimzi creates a
new one), then `kubectl -n noteflow rollout restart deploy/backend deploy/worker`.

### What Strimzi creates for you

```bash
kubectl -n noteflow get pods,svc,secret,pvc -l strimzi.io/cluster=noteflow
```

| Object | Name | Purpose |
|---|---|---|
| Pods | `noteflow-dual-role-0/1/2` | The Kafka brokers/controllers |
| Pod | `noteflow-entity-operator-...` | Topic + User Operators |
| Service | `noteflow-kafka-bootstrap` | **What clients connect to** (`KAFKA_BOOTSTRAP`) |
| Service | `noteflow-kafka-brokers` | Headless: per-broker DNS names (same idea as 1.5) |
| Secrets | `noteflow-cluster-ca-cert`, ... | Certificates for the TLS listener and internal traffic |
| Secret | `noteflow-app` | The app's Kafka password |
| PVCs | `data-0-noteflow-dual-role-0/1/2` | 20Gi each |
| NetworkPolicy | `noteflow-network-policy-kafka` | Built from `networkPolicyPeers` |
| PDB | `noteflow-kafka` | `maxUnavailable: 1` |

Kafka alone uses about 3 x 1.5Gi = 4.5Gi of memory.

## 3.9 Backend

Files: `k8s/backend/deployment.yaml` (ServiceAccount, Deployment, HPA, PDB) and `service.yaml`.

| Part | What and why |
|---|---|
| no `replicas:` | The HPA owns the count (2 to 6) |
| `strategy: RollingUpdate, maxSurge 1, maxUnavailable 0` | On a new version: start one new pod, wait until it is ready, then stop one old pod. Capacity never drops |
| `revisionHistoryLimit: 5` | Keep 5 old versions for `kubectl rollout undo` |
| initContainer `wait-for-postgres` | `nc -z postgres 5432` in a loop. The app container starts only once PostgreSQL answers, because startup creates tables. Redis, Kafka and ClickHouse are not waited for: the app works without them and reconnects |
| `envFrom` + `env` | ConfigMap values, passwords from Secrets, URLs assembled with `$(VAR)` (1.7) |
| startupProbe `/livez`, 60 x 5 s | Up to 5 minutes for table creation + ClickHouse sync |
| readinessProbe `/health` | Ready only if PostgreSQL is reachable |
| livenessProbe `/livez` | Restart only if the process itself hangs |
| `preStop: sleep 5` | When a pod is stopped, wait 5 s so the Service and ingress stop sending it requests before it exits (no failed requests during rollouts) |
| `runAsUser: 10001` | The `app` user created in `backend/Dockerfile` |
| `tmp` emptyDir 256Mi | Writable `/tmp` |
| HPA | Scale on 70 % CPU or 80 % memory; wait 5 min before scaling down (no flapping) |
| PDB `minAvailable: 1` | A node drain never removes the last backend pod |

**service.yaml**: normal ClusterIP `backend:8000`, used by the ingress, the
frontend's nginx and the worker's startup check.

## 3.10 Worker

File: `k8s/worker/deployment.yaml` (ServiceAccount, Deployment, PDB).

| Part | What and why |
|---|---|
| `image: noteflow-backend:1.0.0`, `command: python -m app.worker` | Same code as the backend, but runs the Kafka consumer loop |
| `replicas: 2` | Fixed (no HPA). More than 3 is useless: the topic has 3 partitions |
| no Service | Nothing connects to the worker |
| initContainer `wait-for-backend` | Waits until `http://backend:8000/health` answers, because the backend creates the schema the worker uses |
| livenessProbe (Python one-liner) | The loop touches `/tmp/worker-heartbeat` about every second; if the file is older than 120 s, the loop is stuck and the container is restarted |
| `terminationGracePeriodSeconds: 60` | Time to finish the current batch on shutdown. Uncommitted messages are redelivered by Kafka anyway |
| PDB `minAvailable: 1` | Imports keep flowing during node maintenance |

## 3.11 Frontend

Files: `k8s/frontend/configmap.yaml`, `deployment.yaml`, `service.yaml`, `ingress.yaml`.

**configmap.yaml (`frontend-nginx`)**: an nginx `default.conf` mounted over the
image's own config.

| Block | Why |
|---|---|
| `listen 8080` | Non-root containers cannot use port 80 |
| `resolver kube-dns...` + `set $backend ...` | Look up the backend at request time, so nginx starts even if the backend does not exist yet. The trailing dot in the names skips the company DNS search domain, whose wildcard record would return a wrong outside address |
| `location ~ ^/(api|docs)` ... | Proxy API calls to the backend. Only used **without** an Ingress (port-forward); with the Ingress, `/api` goes straight to the backend |
| `/assets/` cached 1 year | Vite file names contain a content hash, so they never change |
| `location /` with `try_files ... /index.html` | React routes like `/notes/5` load `index.html`, never cached |

**deployment.yaml**: image `noteflow-frontend:1.0.0` (nginx-unprivileged,
user 101), port 8080, HPA 2 to 4 on CPU, PDB, `/tmp` emptyDir because the root
filesystem is read-only, the ConfigMap mounted at `/etc/nginx/conf.d`.

**service.yaml**: ClusterIP `frontend`, **port 80** to container port 8080
(`targetPort: http`). The ingress talks to port 80.

## 3.12 Ingress (Caddy)

File: `k8s/frontend/ingress.yaml`.

An **Ingress** is a set of routing rules ("this host and path go to that
Service"). An **ingress controller** (Caddy here) is the program that
actually receives the traffic on ports 80/443 and applies the rules.

| Path | Type | Goes to |
|---|---|---|
| `/api` | Prefix | `backend:8000` |
| `/health` | Exact | `backend:8000` |
| `/docs`, `/openapi.json` | Prefix / Exact | `backend:8000` (remove to hide Swagger publicly) |
| `/` | Prefix | `frontend:80` |

The most specific path wins, so `/api/notes` goes to the backend and anything
else to the frontend.

Notes written in the file:

- `ingressClassName: caddy` picks the Caddy controller.
- There is **no `spec.tls`** on purpose: with this Caddy version, listing a
  host under `spec.tls` turns off Caddy's automatic HTTPS for it. Without it,
  Caddy issues the certificate itself (its local CA for `noteflow.localhost`,
  Let's Encrypt for a real domain) and redirects HTTP to HTTPS.
- Ports are numbers (`8000`, `80`), not names, because the Caddy controller
  cannot resolve named Service ports.

---

# Part 4: Checking and troubleshooting

### Everyday commands

```bash
kubectl -n noteflow get pods -o wide                     # what runs where
kubectl -n noteflow describe pod <pod>                   # events: why it is Pending / crashing
kubectl -n noteflow logs <pod> [-c <container>] [--previous]
kubectl -n noteflow get events --sort-by=.lastTimestamp | tail -20
kubectl -n noteflow get hpa                              # current/target CPU and replica count
kubectl -n noteflow top pods                             # live CPU/memory
kubectl -n noteflow get networkpolicy
kubectl -n noteflow get endpoints redis redis-headless   # which pod IPs each Service points to
```

### Connect to the stores

```bash
kubectl -n noteflow exec -it postgres-0 -- psql -U noteflow -d noteflow
kubectl -n noteflow exec -it redis-0 -- sh -c 'redis-cli -a "$REDIS_PASSWORD" --no-auth-warning'
kubectl -n noteflow exec -it clickhouse-0 -- sh -c 'clickhouse-client --user "$CLICKHOUSE_USER" --password "$CLICKHOUSE_PASSWORD"'
```

### Releasing a new version

```bash
docker build -t noteflow-backend:1.0.1 backend
kind load docker-image noteflow-backend:1.0.1 --name k8
# change image: in k8s/backend/deployment.yaml AND k8s/worker/deployment.yaml to 1.0.1
kubectl apply -f k8s/backend/ -f k8s/worker/
kubectl -n noteflow rollout status deploy/backend
kubectl -n noteflow rollout undo deploy/backend           # if something is wrong
```

### Common problems

| Symptom | Likely cause | Fix |
|---|---|---|
| `ErrImageNeverPull` / `ImagePullBackOff` on backend/frontend | Image not loaded into kind | `kind load docker-image ... --name k8` |
| `CreateContainerConfigError` on backend/worker | A Secret is missing (`noteflow-secrets` or `noteflow-app`) | `kubectl -n noteflow get secret`; deploy Kafka first for `noteflow-app` |
| `no matches for kind "Kafka"` | Strimzi operator not installed | Step 5a |
| Pod refused: `violates PodSecurity "restricted"` | A pod without the security settings (1.9) | Add them |
| Backend stuck in `Init:0/1` | Waiting for PostgreSQL | Check `postgres-0` logs and the `allow-to-postgres` policy |
| Worker stuck in `Init:0/1` | Waiting for a ready backend | Fix the backend first |
| Connection timeouts between pods | Blocked by a NetworkPolicy (wrong label?) | Compare `kubectl get pod --show-labels` with the policy |
| HPA shows `<unknown>` | metrics-server missing | Step 2 |
| PVC `postgres-backups` Pending | No backup has run yet | Normal; run `create job --from=cronjob/postgres-backup` |
| 502 from `noteflow.localhost` | Caddy DNS patch missing, or backend not ready | Re-run step 9c; check backend readiness |
| Config change has no effect | Pods read config only at start | Bump `noteflow/config-version` or `rollout restart` |

---

# Quick answers to your questions

**How did you deploy it, from the start?**
Cluster (kind) → metrics-server → build and `kind load` the images →
namespace, ConfigMap, Secret, NetworkPolicies → Strimzi + Kafka →
PostgreSQL, Redis, ClickHouse → backend → worker → frontend → Caddy →
Ingress. Each step waits for what it depends on. Full commands in Part 2.

**Why NetworkPolicies?**
Without them, every pod can connect to every other pod, so a hacked frontend
could reach the database. We block all incoming traffic by default and allow
only the connections the app actually uses (1.6, 3.3).

**Why a headless Redis Service?**
A StatefulSet needs one (`serviceName`) to give each pod a fixed DNS name such
as `redis-0.redis-headless`. With one replica the app does not use it (it uses
the normal `redis` Service), but it is required by convention and ready for
when you add replicas (1.5).

**Why `clusterIP: None`?**
That is what makes a Service *headless*: no virtual IP and no load balancing;
DNS returns the pod IPs directly and each pod gets its own name (1.5).

**Can the headless Service be in a separate file?**
Yes. Kubernetes only sees resources, not files. Put it in
`k8s/redis/service-headless.yaml` and `kubectl apply -f k8s/redis/` still
applies everything (1.2).

**Why labels like `app.kubernetes.io/name` and `app.kubernetes.io/part-of`?**
`name` is what Services, NetworkPolicies, PDBs and the StatefulSet selector
use to find the pods. `part-of: noteflow` groups the whole app, so
`kubectl get all -l app.kubernetes.io/part-of=noteflow` shows everything.
The `app.kubernetes.io/` prefix is the official recommended convention that
tools understand (1.3).

**How is the CronJob configured?**
`30 2 * * *` = every day at 02:30 UTC; it starts a Job whose pod runs
`pg_dump | gzip` into the `postgres-backups` PVC and deletes dumps older than
7 days. `Forbid` prevents overlapping runs; failed runs retry twice; finished
Jobs are cleaned up after a day (3.5).

**How is Kafka deployed?**
Through the Strimzi operator: you install the operator with Helm, then declare
a `KafkaNodePool` (3 pods), a `Kafka` (listeners, security, replication), a
`KafkaTopic` and a `KafkaUser`. Strimzi creates the pods, Services,
certificates, NetworkPolicy and the password Secret `noteflow-app` (3.8).
