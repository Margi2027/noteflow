from .devops_core import CONTENT as _CORE
from .cloud_data import CONTENT as _CLOUD

# {category: {topic: [subtopic dict, ...]}}
CONTENT = {**_CORE, **_CLOUD}
