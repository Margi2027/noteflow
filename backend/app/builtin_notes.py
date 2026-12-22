"""Built-in notes that every deployment must have.

Unlike the demo seed data (controlled by SEED_DUMMY_DATA), these notes are
part of the application itself: they ship inside the backend image and are
ensured on every startup, so a fresh install on any machine (Docker Compose,
kind, a cloud cluster) starts with them.

Rules:
- Categories are matched by name case-insensitively (as the API does), so
  "kafka" and "Kafka" are the same category; it is created only if missing.
- A note is created only when the owner has no note with the same title in
  that category (active or in trash). Existing notes are never overwritten,
  so edits made in the UI are kept.
- Nothing is ever deleted here.

Content format (what the note reader renders, no Markdown symbols):
- Blocks are separated by a blank line.
- A block's first line ending in ":" is its heading (letters first, max ~40
  chars, no other ":"). A heading containing "example", "command" or
  "config" renders its block as code.
- "- " lines become bullet lists, "1. " lines numbered lists.
- "Q:", "A:", "Note:", "Tip:" at line start become bold labels.
- Max 5000 characters per note (the API limit), so long topics are split.

To add another built-in note, append an entry to BUILTIN_NOTES.
"""

from sqlalchemy import func, select

from .models import Category, Note

KAFKA_VS_RABBITMQ = """RabbitMQ (message queue):
RabbitMQ is a message broker used for asynchronous communication between applications. It helps distribute tasks and messages between producers and consumers.

RabbitMQ key characteristics:
- Push-based consumption model.
- Messages are generally removed after successful consumption and acknowledgement.
- The queue acts as a buffer for incoming messages.
- Supports message routing and task distribution.
- Suitable for background jobs and asynchronous processing.

RabbitMQ use cases:
- Background jobs.
- Email sending queues.
- Task distribution.
- Asynchronous application communication.

Apache Kafka (event streaming platform):
Apache Kafka is a distributed event streaming platform used to handle large volumes of events in real time.

Kafka key characteristics:
- Pull-based consumption model.
- Messages are retained for a configurable period, regardless of consumption.
- Works as a durable, distributed event log.
- Multiple consumer groups can independently read the same messages.
- Consumers maintain their own offsets.
- Supports replaying previously stored events.

Kafka use cases:
- Real-time data pipelines.
- IoT sensor data ingestion.
- Clickstream ingestion.
- Large-scale event processing.
- Log aggregation and monitoring pipelines.

Message retention in RabbitMQ:
- Messages are generally deleted after successful consumption and acknowledgement.
- The queue acts as a temporary buffer.

Message retention in Kafka:
- Messages are retained according to a configured retention policy.
- Messages are not deleted just because a consumer has read them.
- Kafka acts as a durable event log.

Consumption model in RabbitMQ:
- Push-based: the broker pushes messages to consumers.
- A message is typically processed by one consumer.

Consumption model in Kafka:
- Pull-based: consumers poll Kafka for messages.
- Multiple consumer groups can independently read the same message.
- Each consumer group maintains its own offset.

E-commerce order with RabbitMQ:
When a customer places an order:
1. The order service publishes an order-processing task.
2. RabbitMQ stores the task in a queue.
3. A worker consumes the task.
4. The worker processes the order.
5. The worker acknowledges the message.
6. RabbitMQ removes the acknowledged message.

E-commerce order with Kafka:
When a customer places an order:
1. The order service publishes an OrderCreated event.
2. Kafka stores the event in a topic.
3. The payment service consumes the event.
4. The inventory service independently consumes the same event.
5. The analytics service also consumes the event.
6. Each consumer group maintains its own offset.

When to choose RabbitMQ:
- You need background job processing.
- You need task distribution among workers.
- You need flexible message routing.
- You need asynchronous communication between services.

When to choose Kafka:
- You need high-throughput event streaming.
- You need durable event storage.
- Multiple independent applications need the same events.
- You need to replay historical events.
- You need real-time data pipelines.

Interview question:
Q: Why would you choose Kafka over RabbitMQ?
A: I would choose Kafka when an application requires high-throughput event streaming, durable event storage, multiple independent consumers, and the ability to replay historical events.
I would choose RabbitMQ when an application requires traditional message queuing, background job processing, task distribution, and flexible message routing.

Quick revision:
- RabbitMQ = message queue.
- Kafka = event streaming platform.
- RabbitMQ = push-based consumption.
- Kafka = pull-based consumption.
- RabbitMQ = messages generally removed after acknowledgement.
- Kafka = messages retained according to the retention policy.
- RabbitMQ = background jobs and task distribution.
- Kafka = real-time pipelines and event processing.
- Kafka consumer offset = the position of a consumer in a partition."""

CLICKHOUSE_INTRO = """What is ClickHouse:
ClickHouse is an open-source, column-oriented, distributed OLAP (Online Analytical Processing) database designed for high-performance analytical workloads.
It is built to process massive volumes of data and run complex analytical queries with very low latency.
It is optimized for read-heavy workloads where queries read specific columns from millions or billions of rows.

In simple words:
ClickHouse is a database used to store and analyze huge amounts of data quickly. It is commonly used for dashboards, monitoring systems, log analytics, and real-time reporting.

How ClickHouse works:
ClickHouse uses column-oriented storage: it stores data column by column instead of keeping complete rows together.
For example, an application stores these columns:
- User ID
- Username
- Location
- Login time
- Response time
To calculate the average response time, ClickHouse reads only the Response time column instead of all columns. This reduces disk I/O and improves query performance.
Note: ClickHouse supports both synchronous and asynchronous operations depending on the operation and configuration. Asynchronous processing is not its defining characteristic; its main strength is fast analytical query processing.

Columnar storage:
- Stores data in a column-oriented format.
- Reads only the required columns during analytical queries.
- Reduces unnecessary disk I/O.
- Provides efficient data compression.

High query performance:
- Executes complex analytical queries quickly.
- Can process billions of rows efficiently.
- Uses parallel query execution and query optimization.
- Suitable for large-scale data analysis.

Distributed architecture:
- Supports distributed data storage across multiple servers.
- Can distribute query execution across multiple nodes.
- Helps handle large datasets and workloads.
- Supports horizontal scaling.

Real-time analytics:
- Supports high-speed data ingestion.
- Allows analytical queries on newly inserted data.
- Useful for real-time and near-real-time dashboards.
- Helps monitor application activity and system performance.

Scalability:
- Scales vertically by adding CPU, RAM, and storage.
- Scales horizontally by adding more servers.
- Handles growing data volumes and query workloads.

Data compression:
- Uses efficient compression algorithms.
- Reduces storage requirements.
- Improves query performance by reading less data from disk.

SQL support:
- Supports SQL-based querying.
- Provides familiar operations such as SELECT, WHERE, GROUP BY, ORDER BY, and JOIN.
- Makes it easy for developers and database engineers to work with analytical data.

ClickHouse vs row-oriented databases:
Traditional row-oriented databases (PostgreSQL, MySQL):
- Store data row by row.
- Suitable for transactional workloads.
- Used for INSERT, UPDATE, DELETE, and individual record retrieval.
ClickHouse (column-oriented):
- Stores data column by column.
- Optimized for analytical queries.
- Efficient for aggregations over millions or billions of records.
- Best for read-heavy analytical workloads.

Important terminology:
- OLAP: Online Analytical Processing, used for analyzing large volumes of data.
- OLTP: Online Transaction Processing, used for day-to-day application transactions.
- Columnar storage: stores values of the same column together.
- Data ingestion: collecting and inserting data into a database.
- Distributed database: stores and processes data across multiple servers.
- Horizontal scaling: adding capacity by adding more servers.
- Query latency: time taken to execute a query.
- Data compression: reducing the storage needed for data."""

CLICKHOUSE_USE_CASES = """Business intelligence and reporting:
Used to generate reports and analyze business data.
- Daily sales reports.
- Monthly revenue analysis.
- Customer activity reports.

Real-time dashboards and monitoring:
Used to analyze application and infrastructure metrics.
- API response-time monitoring.
- Requests-per-second analysis.
- CPU and memory usage analytics.
- Error-rate dashboards.

Log and event analytics:
Used to store and analyze large volumes of application logs and events.
- Application error analysis.
- Web server access-log analysis.
- Security event analytics.
- Infrastructure log analysis.

User behaviour and product analytics:
Used to understand how users interact with applications.
- Number of active users.
- Page views and clicks.
- User session analysis.
- Feature usage tracking.

Large-scale data analysis:
Used to process and analyze massive datasets.
- Historical transaction analysis.
- Large-scale business data analysis.
- Customer activity trends.

DevOps scenario - production monitoring:
You manage a production application that receives millions of API requests every day and need to analyze:
- Total API requests.
- Successful and failed requests.
- Average API response time.
- HTTP 500 errors.
- Traffic patterns.
- Slow API endpoints.

How ClickHouse helps:
1. The application generates logs and events.
2. A data ingestion pipeline collects the logs.
3. The data is inserted into ClickHouse.
4. ClickHouse stores it in a column-oriented format.
5. DevOps engineers run SQL queries to analyze it.
6. Grafana or another dashboard tool visualizes the results.

SQL example:
SELECT
    endpoint,
    count() AS total_requests,
    avg(response_time) AS avg_response_time
FROM application_logs
GROUP BY endpoint
ORDER BY total_requests DESC;

What the query shows:
It finds the most frequently accessed API endpoints and their average response times.

Interview questions:
Q: What is ClickHouse?
A: An open-source, column-oriented, distributed OLAP database designed for high-performance analytical queries on massive datasets.

Q: Why does ClickHouse use columnar storage?
A: Columnar storage lets ClickHouse read only the required columns during analytical queries. This reduces disk I/O, improves compression, and increases query performance.

Q: What is the difference between OLTP and OLAP?
A: OLTP handles day-to-day transactions, such as inserting or updating customer records. OLAP analyzes large datasets using aggregations, reports, and analytical queries.

Q: Can ClickHouse handle real-time analytics?
A: Yes. It supports high-speed data ingestion and near-real-time analytical queries, which makes it suitable for monitoring and analytics dashboards.

Q: Is ClickHouse a replacement for PostgreSQL?
A: Not necessarily. PostgreSQL is used for transactional workloads, while ClickHouse is optimized for analytical workloads. Both can work together in the same architecture.

Quick revision:
- ClickHouse = open-source analytical database.
- Database type = column-oriented.
- Workload = OLAP.
- Main purpose = fast analytical query processing.
- Storage = columnar.
- Architecture = distributed.
- Scaling = vertical and horizontal.
- Common uses = monitoring, dashboards, logs, reporting, and product analytics.
- Main advantage = analyzes massive datasets with low query latency.

In short:
ClickHouse is designed for fast, scalable, and cost-efficient analytical query processing on massive datasets. Unlike row-oriented databases, it is optimized for read-heavy workloads where queries access a subset of columns across a large number of rows."""

# (category, title, content). Titles max 120 chars, content max 5000 chars
# (same limits as the API, so the notes stay editable in the UI).
BUILTIN_NOTES = [
    ("Kafka", "Kafka vs RabbitMQ", KAFKA_VS_RABBITMQ),
    ("ClickHouse", "ClickHouse - Introduction and Key Features", CLICKHOUSE_INTRO),
    ("ClickHouse", "ClickHouse - Use Cases and Interview Questions", CLICKHOUSE_USE_CASES),
]


def ensure_builtin_notes(db, owner):
    """Create any missing built-in note for `owner`. Returns notes created."""
    created = []
    for category_name, title, content in BUILTIN_NOTES:
        category = db.scalar(
            select(Category)
            .where(
                Category.user_id == owner.id,
                func.lower(Category.name) == category_name.lower(),
            )
            .order_by(Category.id)
            .limit(1)
        )
        if category is None:
            category = Category(user_id=owner.id, name=category_name)
            db.add(category)
            db.flush()

        exists = db.scalar(
            select(Note.id)
            .where(
                Note.user_id == owner.id,
                Note.category_id == category.id,
                Note.title == title,
            )
            .limit(1)
        )
        if exists is None:
            note = Note(
                title=title,
                content=content,
                user_id=owner.id,
                category_id=category.id,
            )
            db.add(note)
            created.append(note)

    if created:
        db.commit()
    return created
