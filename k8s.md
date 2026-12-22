NoteFlow on Kubernetes - Deployment Guide
=========================================

Deploys PostgreSQL, Redis, ClickHouse, the Backend and the Frontend,
reachable at https://noteflow.localhost (no port-forward needed).

    Cluster   : kind "k8"  (context kind-k8)
    Namespace : noteflow
    Run from  : project root (noteflow-new/)
    Order     : Cluster -> Config -> PostgreSQL -> Redis -> ClickHouse -> Backend -> Frontend + HTTPS

The backend goes last because it waits for PostgreSQL before it starts.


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


Step 0 - Namespace, Config and Secrets
--------------------------------------

Deploy:

    kubectl apply -f k8s/namespace.yaml
    kubectl apply -f k8s/configmap.yaml
    kubectl apply -f k8s/secrets.yaml

Verify:

    kubectl -n noteflow get cm noteflow-config secret noteflow-secrets

Note: never commit secrets.yaml. If you don't have it yet, create the
Secret directly instead:

    kubectl -n noteflow create secret generic noteflow-secrets \
      --from-literal=POSTGRES_PASSWORD="$(openssl rand -hex 24)" \
      --from-literal=REDIS_PASSWORD="$(openssl rand -hex 24)" \
      --from-literal=CLICKHOUSE_PASSWORD="$(openssl rand -hex 24)" \
      --from-literal=JWT_SECRET="$(openssl rand -hex 32)" \
      --from-literal=ADMIN_PASSWORD='ChooseAStrongPassword!'


Step 1 - PostgreSQL
-------------------

Deploy:

    kubectl apply -f k8s/postgres/
    kubectl -n noteflow rollout status statefulset/postgres --timeout=5m

Verify:

    kubectl -n noteflow get pvc
    kubectl -n noteflow exec postgres-0 -- psql -U noteflow -d noteflow -c 'select version();'

Note: data-postgres-0 should be Bound. postgres-backups stays Pending
until the first nightly backup runs (02:30 UTC). This is normal.
To run a backup now:

    kubectl -n noteflow create job --from=cronjob/postgres-backup backup-now


Step 2 - Redis
--------------

Deploy:

    kubectl apply -f k8s/redis/
    kubectl -n noteflow rollout status statefulset/redis --timeout=3m

Verify (should print PONG):

    kubectl -n noteflow exec redis-0 -- sh -c 'redis-cli -a "$REDIS_PASSWORD" --no-auth-warning ping'


Step 3 - ClickHouse
-------------------

Deploy:

    kubectl apply -f k8s/clickhouse/
    kubectl -n noteflow rollout status statefulset/clickhouse --timeout=5m

Verify (should list notes_analytics):

    kubectl -n noteflow exec clickhouse-0 -- sh -c 'clickhouse-client --user "$CLICKHOUSE_USER" --password "$CLICKHOUSE_PASSWORD" -q "SHOW DATABASES"'


Step 4 - Backend
----------------

4a. Build the image and load it into kind:

    docker build -t noteflow-backend:1.0.0 backend
    kind load docker-image noteflow-backend:1.0.0 --name k8

4b. Create the placeholder Kafka secret:

    kubectl -n noteflow create secret generic noteflow-app --from-literal=password=placeholder

Note: this is needed until Kafka is deployed. Without it the backend
pods stay in CreateContainerConfigError.

4c. Deploy:

    kubectl apply -f k8s/backend/
    kubectl -n noteflow rollout status deployment/backend --timeout=6m

Verify:

    kubectl -n noteflow logs deploy/backend --tail=50
    kubectl -n noteflow port-forward svc/backend 8000:8000 &
    curl -s localhost:8000/health; echo
    curl -s localhost:8000/livez; echo
    kill %1

Note: without Kafka the backend works normally. Only note imports fail.


Step 5 - Frontend and HTTPS (Caddy Ingress)
-------------------------------------------

5a. Load the image and deploy the frontend:

    kind load docker-image noteflow-frontend:1.0.0 --name k8
    kubectl apply -f k8s/frontend/configmap.yaml -f k8s/frontend/deployment.yaml -f k8s/frontend/service.yaml
    kubectl -n noteflow rollout status deployment/frontend

5b. Install the Caddy ingress controller:

    helm repo add caddy https://caddyserver.github.io/ingress/
    helm repo update
    helm install caddy caddy/caddy-ingress-controller --version 1.3.0 -n caddy-system --create-namespace --set replicaCount=1 --set minikube=true --set loadBalancer.enabled=false --set service.externalTrafficPolicy=null --set-string nodeSelector.ingress-ready=true

5c. Patch Caddy (company DNS fix + restart strategy for host ports):

    kubectl -n caddy-system patch deploy caddy-caddy-ingress-controller -p '{"spec":{"strategy":{"type":"Recreate","rollingUpdate":null},"template":{"spec":{"dnsConfig":{"options":[{"name":"ndots","value":"1"}]}}}}}'
    kubectl -n caddy-system rollout status deploy/caddy-caddy-ingress-controller

Note: run 5c again after any "helm upgrade" of Caddy. See KUBERNETES.md
Step 9 for why these fixes are needed.

5d. Create the Ingress:

    kubectl apply -f k8s/frontend/ingress.yaml

Verify:

    curl -sk https://noteflow.localhost/health                                  # {"status":"ok"}
    curl -sk -o /dev/null -w "%{http_code}\n" https://noteflow.localhost/       # 200
    curl -s  -o /dev/null -w "%{http_code}\n" http://noteflow.localhost/        # 308 (to https)

Open https://noteflow.localhost in your browser. Caddy makes its own
certificate, so the browser warns once. To trust it, export Caddy's root
certificate and import it in the browser (KUBERNETES.md Step 9f):

    mkdir -p ~/.noteflow-certs
    kubectl -n caddy-system get secret caddy.ingress--pki.authorities.local.root.crt -o jsonpath='{.data.value}' | base64 -d > ~/.noteflow-certs/caddy-root.crt


Step 6 - Final Check
--------------------

    kubectl -n noteflow get pods,svc,pvc,ingress,hpa,pdb
    kubectl -n caddy-system get pods

Expected result:

    postgres-0           1/1  Running
    redis-0              1/1  Running
    clickhouse-0         1/1  Running
    backend-xxxx   (2)   1/1  Running
    frontend-xxxx  (2)   1/1  Running
    caddy-...            1/1  Running   (namespace caddy-system)

App:       https://noteflow.localhost
API docs:  https://noteflow.localhost/docs


Later - When You Deploy Kafka
-----------------------------

Delete the placeholder secret first, so Strimzi can create the real one.
After Kafka is ready, restart the backend to pick up the real password.

    kubectl -n noteflow delete secret noteflow-app
    # deploy Strimzi and k8s/kafka/ (see KAFKA.md / KUBERNETES.md)
    kubectl -n noteflow wait kafka/noteflow --for=condition=Ready --timeout=15m
    kubectl -n noteflow rollout restart deploy/backend


Troubleshooting
---------------

Backend stuck in Init:0/1 (PostgreSQL not ready):

    kubectl -n noteflow logs postgres-0

CreateContainerConfigError (a Secret or key is missing):

    kubectl -n noteflow describe pod -l app.kubernetes.io/name=backend

ErrImageNeverPull / ImagePullBackOff (image not in kind):

    Redo Step 4a.

Pod stuck in Pending (PVC or quota problem):

    kubectl -n noteflow describe pod <pod-name>

CrashLoopBackOff:

    kubectl -n noteflow logs <pod-name> --previous


Useful Commands
---------------

Watch pods:

    kubectl -n noteflow get pods -w

Follow backend logs:

    kubectl -n noteflow logs -f deploy/backend

Restart backend:

    kubectl -n noteflow rollout restart deploy/backend

Roll back backend:

    kubectl -n noteflow rollout undo deploy/backend

Open a SQL shell:

    kubectl -n noteflow exec -it postgres-0 -- psql -U noteflow -d noteflow
