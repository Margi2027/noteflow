Deploying NoteFlow on Kubernetes (Step-by-Step)

This guide explains how to deploy NoteFlow on a local Kubernetes cluster using kind (Kubernetes in Docker).

It covers the basic Kubernetes concepts, deployment order, Docker image creation, configuration, secrets, and deploying the frontend.

Part 1: Basic Kubernetes Terms

Before deploying NoteFlow, understand the Kubernetes resources used in the deployment files.

Term	What it means	Where it is used in NoteFlow
Pod	The smallest deployable unit in Kubernetes. It runs one or more containers.	backend-xxxx, postgres-0
Deployment	Maintains a specified number of identical pods and replaces them if they fail. Used for stateless applications.	frontend, backend, worker
StatefulSet	Manages pods with stable names and persistent storage. Commonly used for databases.	postgres, redis, clickhouse
Service	Provides a stable internal network address for accessing a group of pods.	Every service.yaml
ConfigMap	Stores non-sensitive configuration such as hostnames and database names.	configmap.yaml
Secret	Stores sensitive information such as passwords, tokens, and keys.	secrets.yaml
PVC (PersistentVolumeClaim)	Requests persistent storage that remains available across pod restarts.	volumeClaimTemplates in StatefulSets
Namespace	Logically separates and groups Kubernetes resources.	noteflow
Ingress	Defines rules that route external HTTP/HTTPS traffic to Kubernetes Services.	frontend/ingress.yaml
Ingress Controller	Receives external traffic and implements the Ingress rules.	Caddy
Operator	Automates the installation and management of complex applications.	Strimzi manages Kafka
Part 2: Correct Deployment Order

The deployment order is important because some components depend on others.

Follow this sequence to avoid deployment errors.

Step	Component	Purpose
1	kind Cluster	Creates the Kubernetes environment and maps ports 80/443.
2	Build and Load Docker Images	Builds application images and makes them available inside kind.
3	Namespace	Creates the noteflow namespace.
4	ConfigMap and Secrets	Provides application configuration and credentials.
5	Frontend	Deploys the NoteFlow frontend.
6	Redis	Deploys the Redis service.
7	PostgreSQL	Deploys the PostgreSQL database.
8	ClickHouse	Deploys the ClickHouse database.
9	Kafka	Installs the Strimzi Operator and deploys Kafka.
10	Backend	Deploys the backend API, which depends on the databases and Kafka.
11	Worker	Deploys the background worker. Its initContainer waits for backend health.
12	Caddy and Ingress	Configures external HTTP/HTTPS access.
13	Network Policies	Applies network security restrictions.

Important: Deploying the frontend before the backend is possible because the frontend does not require the backend to be running during pod creation. However, application features that communicate with the backend will only work once the backend is available.

Part 3: Deployment Steps
Step 1: Create the kind Kubernetes Cluster

File: kind-cluster.yaml

Why do we need this?

kind runs Kubernetes inside Docker containers.

The extraPortMappings configuration connects ports 80 and 443 on your local machine to the Kubernetes control-plane container.

This allows your browser to access applications through the Caddy Ingress Controller.

Commands

First, delete any existing cluster with the same name:

bash
kind delete cluster --name k8


Create a new cluster using the configuration file:

bash
kind create cluster --config kind-cluster.yaml --wait 120s


Verify that the cluster is running:

bash
kubectl get nodes


Expected output:

text
NAME                 STATUS   ROLES           AGE   VERSION
k8-control-plane     Ready    control-plane   ...   ...

Install Metrics Server

NoteFlow uses Horizontal Pod Autoscaling (HPA) for the frontend and backend.

Metrics Server provides CPU and memory usage metrics required by HPA.

Install Metrics Server using the command specified in KUBERNETES.md, Step 2.

Verify that metrics are available:

bash
kubectl top nodes

Step 2: Build Docker Images and Load Them into kind
Why do we need this?

Kubernetes runs containers using Docker images, not directly from source code.

kind maintains its own container image environment. Therefore, images built on your local machine must be loaded into the kind cluster.

Build the Frontend Image
bash
docker build -t noteflow-frontend:1.0.0 ./frontend

Build the Backend Image
bash
docker build -t noteflow-backend:1.0.0 ./backend


Note: The worker uses the same backend Docker image.

Load Images into kind
bash
kind load docker-image noteflow-frontend:1.0.0 noteflow-backend:1.0.0 --name k8

Important

The image tags must match the image names and tags specified in:

k8s/frontend/deployment.yaml
k8s/backend/deployment.yaml

For example:

yaml
image: noteflow-frontend:1.0.0


If the image tag does not match, Kubernetes may fail to start the container.

Step 3: Create the Kubernetes Namespace

File: k8s/namespace.yaml

Why do we need a Namespace?

A Namespace logically groups all NoteFlow Kubernetes resources in one place.

Instead of managing resources across the default namespace, we deploy everything inside the noteflow namespace.

What does namespace.yaml contain?

It contains the following Kubernetes configurations:

Namespace: Creates the noteflow namespace.
LimitRange: Defines default CPU and memory requests or limits for containers that do not specify their own.
ResourceQuota: Sets maximum resource consumption for the namespace.
Pod Security Standards: Applies the restricted Pod Security Admission policy to prevent workloads from running with unnecessary privileges.
Apply the Namespace Configuration
bash
kubectl apply -f k8s/namespace.yaml


Verify that the namespace was created:

bash
kubectl get ns noteflow


Check the namespace resources:

bash
kubectl get limitrange,resourcequota -n noteflow


Important: The restricted Pod Security policy requires compatible security settings in the pod specifications. NoteFlow's containers should use settings such as runAsNonRoot: true and other required restricted-security settings.

Step 4: Apply ConfigMap and Secrets

Configuration and credentials are required before deploying the application components.

4.1 ConfigMap

File: k8s/configmap.yaml

A ConfigMap stores non-sensitive application configuration.

Examples include:

PostgreSQL hostname
Redis hostname
ClickHouse hostname
Database names
Application environment settings

Example:

yaml
POSTGRES_HOST: "postgres"
REDIS_HOST: "redis"

How does this work?

Inside Kubernetes, pods communicate with each other using Service names.

For example:

text
postgres:5432
redis:6379


The backend does not need to know the actual IP address of the PostgreSQL or Redis pod.

Kubernetes DNS automatically resolves the Service name to the appropriate Service address.

Apply the ConfigMap:

bash
kubectl apply -f k8s/configmap.yaml

4.2 Secrets

File: k8s/secrets.yaml

Secrets store sensitive application information, such as:

PostgreSQL passwords
Redis passwords
JWT secrets
API keys
Database credentials

Secrets are separated from ConfigMaps because sensitive information should not be stored alongside normal application configuration.

For NoteFlow:

The secrets file should be included in .gitignore.
Do not commit actual passwords or credentials to GitHub.
Restrict access to Kubernetes Secrets using RBAC.
Enable appropriate encryption at rest for production environments.

Apply the Secrets:

bash
kubectl apply -f k8s/secrets.yaml

Verify ConfigMap and Secrets
bash
kubectl get configmap,secret -n noteflow


At this point, the namespace and application configuration are ready.

Step 5: Deploy the Frontend

The frontend is the user-facing application of NoteFlow.

It is deployed using a Kubernetes Deployment and exposed internally through a Kubernetes Service.

Update the Frontend Image (if required)

If you make changes to the frontend application, build a new image version.

For example:

bash
docker build -t noteflow-frontend:1.1.0 ./frontend


Load the new image into kind:

bash
kind load docker-image noteflow-frontend:1.1.0 --name k8


Make sure the image tag in deployment.yaml matches:

yaml
image: noteflow-frontend:1.1.0

Apply Frontend Deployment and Service
bash
kubectl apply -f k8s/frontend/deployment.yaml
kubectl apply -f k8s/frontend/service.yaml


Alternatively, apply both files together:

bash
kubectl apply -f k8s/frontend/deployment.yaml \
  -f k8s/frontend/service.yaml

Verify the Frontend Deployment

Check the Deployment:

bash
kubectl get deployments -n noteflow


Check the Pods:

bash
kubectl get pods -n noteflow


Check the frontend Service:

bash
kubectl describe svc frontend -n noteflow


Check EndpointSlices:

bash
kubectl get endpointslice -n noteflow


EndpointSlices show the network endpoints associated with Kubernetes Services.

If the frontend pod is running and ready, its Service should have a ready endpoint.

Access the Frontend Using Port Forwarding

For local testing, forward port 80 of the frontend Service to port 8089 on your machine:

bash
kubectl -n noteflow port-forward svc/frontend 8089:80


Keep this terminal running.

Open your browser and visit:

text
http://localhost:8089


You should now be able to access the NoteFlow frontend.

Step 1: Redis (the cache)
Files:

redis/statefulset.yaml: ServiceAccount, ConfigMap redis-config (the redis.conf file) and the StatefulSet (5 Gi disk).
redis/service.yaml: the redis and redis-headless Services.
Things to notice in the file:

args: ["/etc/redis/redis.conf", "--requirepass", "$(REDIS_PASSWORD)"]: the password comes from your Secret.
maxmemory 384mb with allkeys-lru: when the cache is full, Redis drops the oldest keys instead of crashing.
rename-command FLUSHALL "": disables the dangerous "delete everything" commands.

kubectl apply -f k8s/redis/
kubectl -n noteflow get pods,pvc -w        # wait: redis-0 1/1 Running, PVC Bound  (Ctrl+C)
kubectl -n noteflow exec redis-0 -- sh -c 'redis-cli -a "$REDIS_PASSWORD" --no-auth-warning ping'   # PONG
Step 2: PostgreSQL (the main database, where your notes live)
Files:

postgres/statefulset.yaml: 20 Gi disk.
postgres/service.yaml.
postgres/backup-cronjob.yaml: a CronJob, which Kubernetes runs on a schedule (every night at 02:30). It runs pg_dump to back up the database.
Things to notice in the file:

POSTGRES_DB and POSTGRES_USER come from the ConfigMap; POSTGRES_PASSWORD comes from the Secret.
readOnlyRootFilesystem: true: Postgres can only write to the mounted folders (/var/lib/postgresql for data, plus /tmp and /var/run/postgresql).
startupProbe with failureThreshold: 60: Postgres gets up to 5 minutes on first start before Kubernetes counts it as failed.

kubectl apply -f k8s/postgres/
kubectl -n noteflow get pods,pvc -w        # postgres-0 1/1 Running
kubectl -n noteflow exec postgres-0 -- sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "select version();"'
Step 3: ClickHouse (analytics)
Files:

clickhouse/statefulset.yaml: ConfigMap clickhouse-config (an XML setting file) and the StatefulSet (20 Gi disk).
clickhouse/service.yaml: two ports. 8123 is HTTP, which your backend uses; 9000 is ClickHouse's native protocol.
ClickHouse is only a copy of your notes, used for the charts. Postgres is the real source: the backend copies everything over again each time it starts. So losing the ClickHouse disk loses no data.


kubectl apply -f k8s/clickhouse/
kubectl -n noteflow get pods -w            # clickhouse-0 1/1 Running
kubectl -n noteflow exec clickhouse-0 -- wget -qO- http://127.0.0.1:8123/ping     # Ok.


Step 4: Kafka (the message queue between backend and worker)
Kafka works differently from the other three: you don't write the pods yourself. You install an operator (Strimzi) that knows how to run Kafka, then describe what you want and Strimzi builds it.


You write:  kind: Kafka  (3 nodes, port 9092, password login)
                │
Strimzi reads it and creates: pods noteflow-dual-role-0/1/2, Services, disks,
                              certificates, the "noteflow-kafka-bootstrap" Service
You write:  kind: KafkaUser "noteflow-app"
                │
Strimzi creates: the user + a Secret "noteflow-app" with a generated password
kind: Kafka isn't built into Kubernetes. The operator adds it as a CRD (Custom Resource Definition), so the operator must be installed first.

4a. Install the Strimzi operator (with Helm, a package manager for Kubernetes):


helm repo add strimzi https://strimzi.io/charts/ && helm repo update
helm install strimzi strimzi/strimzi-kafka-operator --version 1.4.0 \
  --namespace strimzi --create-namespace --set watchNamespaces="{noteflow}"
kubectl -n strimzi get pods -w             # strimzi-cluster-operator-... 1/1 Running
kubectl get crd | grep strimzi             # kafkas.kafka.strimzi.io etc. now exist
watchNamespaces="{noteflow}" tells Strimzi to manage Kafka only in your noteflow namespace.

4b. Create Kafka:

File	What Strimzi makes from it
kafka/kafka.yaml	KafkaNodePool: 3 pods, each 1.5 Gi of memory and a 20 Gi disk. Kafka: the cluster settings. Port 9092 requires a password (scram-sha-512), and only backend and worker pods may connect (networkPolicyPeers).
kafka/topic.yaml	The topic noteflow.imports with 3 partitions, so up to 3 workers can read in parallel.
kafka/user.yaml	The user noteflow-app. It may only read and write that one topic (ACLs).

kubectl apply -f k8s/kafka/
kubectl -n noteflow wait kafka/noteflow --for=condition=Ready --timeout=15m    # takes 3-5 min
kubectl -n noteflow get pods                     # noteflow-dual-role-0/1/2 + entity-operator
kubectl -n noteflow get kafkatopic,kafkauser     # READY True
kubectl -n noteflow get secret noteflow-app      # the password Strimzi generated for the backend
Final check after all four

kubectl -n noteflow get pods,pvc,svc
Expected: redis-0, postgres-0, clickhouse-0 and noteflow-dual-role-0/1/2 all Running, and every PVC Bound.

If a pod isn't Running:

Status	Meaning	Check with
Pending	No space or memory available, or the disk isn't ready	kubectl -n noteflow describe pod <name> (read Events at the bottom)
CreateContainerConfigError	A Secret or ConfigMap key is missing	describe pod
CrashLoopBackOff	The app starts, then crashes	kubectl -n noteflow logs <name>
OOMKilled	Not enough memory	Free up RAM, or use 1 Kafka node (see below)
Do Redis, PostgreSQL and ClickHouse first. For Kafka, your files ask for 3 Kafka nodes (about 4.5 GB of RAM), which is the production-style setup that keeps working if one node fails. On this laptop that's tight even after stopping Docker Compose. For learning, 1 Kafka node (about 1.5 GB) is enough, but it needs small changes in kafka.yaml and topic.yaml.

