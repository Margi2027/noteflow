NoteFlow on Kubernetes - Quick Deploy Commands
==============================================

Copy-paste steps to deploy the whole app on the local kind cluster,
reachable at https://noteflow.localhost (no port-forward needed).
Explanations for every step are in KUBERNETES.md.

    Cluster   : kind "k8"  (context kind-k8, 1 node)
    Namespaces: noteflow (app), noteflow-kafka (Kafka), strimzi, caddy-system
    Run from  : project root (noteflow-new/)
    Order     : Cluster -> Config -> PostgreSQL -> Redis -> ClickHouse -> Kafka
                -> Backend -> Worker -> Frontend -> Caddy + Ingress -> NetworkPolicies


Before You Start - Create the kind Cluster
------------------------------------------

The cluster maps ports 80 and 443 of this machine into the cluster
(kind-cluster.yaml in the project root). Ports can only be set at creation.

    ss -ltn | grep -E ':(80|443)\s' || echo "80 and 443 are free"
    kind create cluster --config kind-cluster.yaml --wait 120s

Verify:

    kubectl config current-context        # kind-k8
    kubectl get nodes                     # k8-control-plane  Ready
    docker port k8-control-plane          # 80 and 443 -> 127.0.0.1

Note: if a cluster "k8" already exists without these ports, delete it first
with "kind delete cluster --name k8". Everything inside it is lost.


Step 1 - Build and Load the Images
----------------------------------

kind cannot see your local Docker images, so load them into the node.
Use a new tag for every change (the manifests use these tags).

    docker build -t noteflow-backend:1.0.0  backend
    docker build -t noteflow-frontend:1.1.0 frontend
    kind load docker-image noteflow-backend:1.0.0  --name k8
    kind load docker-image noteflow-frontend:1.1.0 --name k8

Verify:

    docker exec k8-control-plane crictl images | grep noteflow

The worker uses the same noteflow-backend image.


Step 2 - Namespaces, Config and Secrets
---------------------------------------

    kubectl apply -f k8s/namespace.yaml       # noteflow + noteflow-kafka, LimitRange, ResourceQuota
    kubectl apply -f k8s/configmap.yaml
    kubectl apply -f k8s/secrets.yaml

Verify:

    kubectl get ns noteflow noteflow-kafka
    kubectl -n noteflow get cm noteflow-config secret noteflow-secrets

Note: never commit secrets.yaml. If you don't have it yet, create the
Secret directly instead (5 keys):

    kubectl -n noteflow create secret generic noteflow-secrets \
      --from-literal=POSTGRES_PASSWORD="$(openssl rand -hex 24)" \
      --from-literal=REDIS_PASSWORD="$(openssl rand -hex 24)" \
      --from-literal=CLICKHOUSE_PASSWORD="$(openssl rand -hex 24)" \
      --from-literal=JWT_SECRET="$(openssl rand -hex 32)" \
      --from-literal=ADMIN_PASSWORD='ChooseAStrongPassword!'


Step 3 - PostgreSQL
-------------------

    kubectl apply -f k8s/postgres/
    kubectl -n noteflow rollout status statefulset/postgres --timeout=5m

Verify:

    kubectl -n noteflow get pvc
    kubectl -n noteflow exec postgres-0 -- psql -U noteflow -d noteflow -c 'select version();'

Note: data-postgres-0 should be Bound. postgres-backups stays Pending
until the first daily backup runs (12:30 India time). This is normal.
To run a backup now:

    kubectl -n noteflow create job --from=cronjob/postgres-backup backup-now


Step 4 - Redis
--------------

    kubectl apply -f k8s/redis/
    kubectl -n noteflow rollout status statefulset/redis --timeout=3m

Verify (should print PONG):

    kubectl -n noteflow exec redis-0 -- sh -c 'redis-cli -a "$REDIS_PASSWORD" --no-auth-warning ping'


Step 5 - ClickHouse
-------------------

    kubectl apply -f k8s/clickhouse/
    kubectl -n noteflow rollout status statefulset/clickhouse --timeout=5m

Verify (should list notes_analytics):

    kubectl -n noteflow exec clickhouse-0 -- sh -c 'clickhouse-client --user "$CLICKHOUSE_USER" --password "$CLICKHOUSE_PASSWORD" -q "SHOW DATABASES"'


Step 6 - Kafka (Strimzi operator + cluster)
-------------------------------------------

6a. Install the Strimzi operator with Helm. It watches only noteflow-kafka:

    helm repo add strimzi https://strimzi.io/charts/
    helm repo update strimzi
    helm install strimzi strimzi/strimzi-kafka-operator --version 1.4.0 \
      --namespace strimzi --create-namespace \
      --set watchNamespaces="{noteflow-kafka}" \
      --set 'extraEnvs[0].name=STRIMZI_POD_SECURITY_PROVIDER_CLASS' \
      --set 'extraEnvs[0].value=restricted'
    kubectl -n strimzi rollout status deploy/strimzi-cluster-operator

6b. Create the Kafka cluster (1 node), then the topic:

    kubectl apply -f k8s/kafka/cluster.yaml -f k8s/kafka/nodepool.yaml
    kubectl -n noteflow-kafka wait kafka/noteflow-kafka --for=condition=Ready --timeout=15m
    kubectl apply -f k8s/kafka/topic.yaml

Verify:

    kubectl -n noteflow-kafka get kafka,kafkanodepool,kafkatopic,pods
    # kafkatopic noteflow-imports  READY True
    # noteflow-kafka-dual-role-0, noteflow-kafka-entity-operator-...  Running

The app connects to noteflow-kafka-kafka-bootstrap.noteflow-kafka.svc:9092
(KAFKA_BOOTSTRAP in configmap.yaml). There is no Kafka password: only
backend and worker pods from namespace noteflow may connect.


Step 7 - Backend
----------------

    kubectl apply -f k8s/backend/
    kubectl -n noteflow rollout status deployment/backend --timeout=6m

Verify:

    kubectl -n noteflow logs deploy/backend --tail=50
    kubectl -n noteflow port-forward svc/backend 8000:8000 &
    curl -s localhost:8000/health; echo         # {"status":"ok"}
    kill %1

Note: the HPA starts 2 backend pods (minReplicas 2).


Step 8 - Worker
---------------

    kubectl apply -f k8s/worker/
    kubectl -n noteflow rollout status deployment/worker --timeout=5m
    kubectl -n noteflow logs deploy/worker --tail=20

Verify the worker joined Kafka (each partition has a CONSUMER-ID):

    kubectl -n noteflow-kafka exec noteflow-kafka-dual-role-0 -- \
      bin/kafka-consumer-groups.sh --bootstrap-server localhost:9092 \
      --describe --group noteflow-import-workers


Step 9 - Frontend
-----------------

    kubectl apply -f k8s/frontend/deployment.yaml -f k8s/frontend/service.yaml
    kubectl -n noteflow rollout status deployment/frontend

Quick check without the Ingress:

    kubectl -n noteflow port-forward svc/frontend 8080:80     # open http://localhost:8080


Step 10 - Caddy Ingress Controller and HTTPS
--------------------------------------------

10a. Install Caddy with Helm (kind settings are in k8s/caddy/values.yaml):

    helm repo add caddy https://caddyserver.github.io/ingress/
    helm repo update caddy
    helm upgrade --install caddy-ingress-controller caddy/caddy-ingress-controller \
      --version 1.3.0 -n caddy-system --create-namespace -f k8s/caddy/values.yaml

10b. Patch Caddy (company DNS fix + restart strategy for host ports):

    kubectl patch deployment caddy-ingress-controller -n caddy-system --type merge -p \
    '{"spec":{"strategy":{"type":"Recreate","rollingUpdate":null},"template":{"spec":{"dnsConfig":{"options":[{"name":"ndots","value":"1"}]}}}}}'
    kubectl -n caddy-system rollout status deploy/caddy-ingress-controller

Check the patch is in place (also after any "helm upgrade" of Caddy):

    kubectl get deploy caddy-ingress-controller -n caddy-system \
      -o jsonpath='{.spec.template.spec.dnsConfig}{"\n"}{.spec.strategy.type}{"\n"}'
    # {"options":[{"name":"ndots","value":"1"}]}
    # Recreate

See KUBERNETES.md Step 10 for why these fixes are needed.

10c. Create the Ingress:

    kubectl apply -f k8s/frontend/ingress.yaml
    kubectl -n noteflow get ingress noteflow

Verify:

    curl -sk https://noteflow.localhost/health                                  # {"status":"ok"}
    curl -sk -o /dev/null -w "%{http_code}\n" https://noteflow.localhost/       # 200
    curl -s  -o /dev/null -w "%{http_code}\n" http://noteflow.localhost/        # 308 (to https)

Open https://noteflow.localhost in your browser. Caddy makes its own
certificate, so the browser warns until you trust Caddy's root CA
(KUBERNETES.md Step 10e).


Step 11 - NetworkPolicies (optional, recommended)
-------------------------------------------------

Deny all inbound traffic in namespace noteflow, then allow only the paths
the app uses (Caddy -> frontend/backend, backend/worker -> data stores):

    kubectl apply -f k8s/network-policies.yaml
    kubectl -n noteflow get networkpolicy

Then repeat the curl checks from Step 10c.


Final Check
-----------

    kubectl -n noteflow get pods,svc,pvc,ingress,hpa,pdb
    kubectl -n noteflow-kafka get pods
    kubectl -n caddy-system get pods

Expected result:

    postgres-0                       1/1  Running
    redis-0                          1/1  Running
    clickhouse-0                     1/1  Running
    backend-xxxx   (2)               1/1  Running   (HPA 2-4)
    worker-xxxx    (1)               1/1  Running
    frontend-xxxx  (1)               1/1  Running   (HPA 1-3)
    noteflow-kafka-dual-role-0       1/1  Running   (namespace noteflow-kafka)
    noteflow-kafka-entity-operator   1/1  Running   (namespace noteflow-kafka)
    caddy-ingress-controller-...     1/1  Running   (namespace caddy-system)

App:       https://noteflow.localhost
API docs:  https://noteflow.localhost/docs
Login:     admin / ADMIN_PASSWORD from k8s/secrets.yaml


Troubleshooting
---------------

| Symptom                                   | Check                                                         |
|-------------------------------------------|---------------------------------------------------------------|
| Backend stuck in Init:0/1                 | PostgreSQL not ready: kubectl -n noteflow logs postgres-0     |
| Worker stuck in Init:0/1                  | No ready backend: check the backend first                     |
| CreateContainerConfigError                | A Secret key is missing: kubectl describe pod <name>          |
| ErrImageNeverPull / ImagePullBackOff      | Image not in kind: redo Step 1                                |
| Pod Pending                               | PVC or quota problem: kubectl -n noteflow describe pod <name> |
| CrashLoopBackOff                          | kubectl -n noteflow logs <pod-name> --previous                |
| KafkaTopic not Ready                      | Label strimzi.io/cluster must be noteflow-kafka               |
| 502 from Caddy, log shows 103.180.115.15  | DNS patch missing: redo Step 10b                              |
| HPA shows <unknown>                       | metrics-server not installed (KUBERNETES.md Step 2)           |


Useful Commands
---------------

    kubectl -n noteflow get pods -w                       # watch pods (Ctrl+C to stop)
    kubectl -n noteflow logs -f deploy/backend            # follow backend logs
    kubectl -n noteflow rollout restart deploy/backend    # restart backend
    kubectl -n noteflow rollout undo deploy/backend       # roll back backend
    kubectl -n noteflow exec -it postgres-0 -- psql -U noteflow -d noteflow
