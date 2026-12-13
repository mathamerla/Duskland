"""Synthetic native report with an OS inventory and no real vulnerability data."""
IMAGE_ID = 'sha256:' + 'b' * 64


def clean_report():
    return {'SchemaVersion': 2, 'ArtifactType': 'container_image',
            'Metadata': {'ImageID': IMAGE_ID, 'OS': {'Family': 'debian', 'Name': '13'}},
            'Results': [{'Target': 'synthetic (debian 13)', 'Class': 'os-pkgs', 'Type': 'debian',
                         'Packages': [{'Name': 'synthetic', 'Version': '1'}]}]}
