"""A business ICP for the discovery and pipeline tests.

The local sellbird.local.yaml is on the consumer ICP, where business
discovery is off. These tests exercise business discovery, so they build
their own business ICP here instead of reading the live file.
"""

from sellbird.config import ICPConfig, load_config


def business_config():
    config = load_config()
    icp = ICPConfig(
        model="business",
        industries=["construction company", "restaurant"],
        company_size="10-100 employees",
        titles=["Owner"],
        geography=["Denver, CO"],
    )
    return config.model_copy(update={"icp": icp})
