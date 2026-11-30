#!/usr/bin/env python3
"""Build deterministic credential-free packages and their download metadata."""
import base64
import argparse
import hashlib
import io
import json
import re
from pathlib import Path
import zipfile
from release import FILES, manifest_for

ROOT = Path(__file__).resolve().parent.parent


def build(source, prefix="cloudstick-bundle"):
    source = Path(source)
    manifest = manifest_for(source)
    contents = {name: (source / name).read_bytes() for name in FILES}
    contents['manifest.json'] = (json.dumps(manifest, sort_keys=True) + '\n').encode()
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name, data in sorted(contents.items()):
            info = zipfile.ZipInfo(prefix + '/' + name, date_time=(2020, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100600 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, data)
    data = output.getvalue()
    return data, {'schemaVersion': 1, 'version': manifest['version'],
                  'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data)}


def build_health(source):
    source = Path(source)
    output = io.BytesIO()
    names = ('health_agent.py', 'health_checks.py', 'cloudstick-health.service', 'install-health.sh', 'test_health.py')
    with zipfile.ZipFile(output, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name in (*names, 'README.md'):
            info = zipfile.ZipInfo('cloudstick-health/' + name, date_time=(2020, 1, 1, 0, 0, 0))
            info.create_system = 3
            info.external_attr = 0o100600 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, (source / ('HEALTH-README.md' if name == 'README.md' else name)).read_bytes())
    return output.getvalue()


def check(root=ROOT):
    root = Path(root)
    generated = (root / 'src/lib/cloudstick/bundle-data.ts').read_text()
    data = (root / 'public/downloads/cloudstick-bundle.zip').read_bytes()
    def embedded(name):
        match = re.search('export const ' + name + r' =\s*"([^"\n]+)";', generated)
        if not match: raise ValueError('Missing embedded package')
        return base64.b64decode(match.group(1), validate=True)
    if embedded('bundleBase64') != data:
        raise ValueError('Embedded full package is stale')
    match = re.search(r'export const bundleManifest = \{([^}]+)\} as const;', generated)
    metadata = {key: json.loads(value) for key, value in re.findall(
        r'(bytes|schemaVersion|sha256|version):\s*("[^"\n]*"|[0-9]+)', match.group(1))} if match else None
    expected_metadata = {'schemaVersion': 1, 'version': (root / 'pi/VERSION').read_text().strip(),
                         'sha256': hashlib.sha256(data).hexdigest(), 'bytes': len(data)}
    if metadata != expected_metadata:
        raise ValueError('Download manifest is stale')
    expected = manifest_for(root / 'pi')
    for filename, prefix in (('cloudstick-bundle.zip', 'cloudstick-bundle'), ('cloudstick-progress.zip', 'cloudstick-progress')):
        with zipfile.ZipFile(root / 'public/downloads' / filename) as archive:
            names = {prefix + '/' + n for n in (*FILES, 'manifest.json')}
            if set(archive.namelist()) != names or len(archive.infolist()) != len(names):
                raise ValueError('Package member mismatch')
            if json.loads(archive.read(prefix + '/manifest.json')) != expected:
                raise ValueError('Package source manifest is stale')
            for name in FILES:
                if archive.read(prefix + '/' + name) != (root / 'pi' / name).read_bytes():
                    raise ValueError('Package source file is stale')
    health = (root / 'public/downloads/cloudstick-health.zip').read_bytes()
    if embedded('healthBase64') != health:
        raise ValueError('Embedded health package is stale')
    with zipfile.ZipFile(io.BytesIO(health)) as archive:
        names = ('health_agent.py', 'health_checks.py', 'cloudstick-health.service', 'install-health.sh', 'test_health.py', 'README.md')
        if set(archive.namelist()) != {'cloudstick-health/' + n for n in names}:
            raise ValueError('Health package members differ')
        for name in names:
            original = 'HEALTH-README.md' if name == 'README.md' else name
            if archive.read('cloudstick-health/' + name) != (root / 'pi' / original).read_bytes():
                raise ValueError('Health package source is stale')
    setup = (root / 'src/lib/cloudstick/setup-check-data.ts').read_text().split('"')[1]
    if base64.b64decode(setup, validate=True) != (root / 'pi/setup-check.sh').read_bytes():
        raise ValueError('Embedded setup checker is stale')
    return metadata


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--check', action='store_true', help='Verify committed packages without rewriting them')
    if parser.parse_args().check:
        print(json.dumps(check()))
        return
    data, metadata = build(ROOT / 'pi')
    (ROOT / 'public/downloads/cloudstick-bundle.zip').write_bytes(data)
    (ROOT / 'src/lib/cloudstick/bundle-data.ts').write_text(
        '// Generated by pi/build_bundle.py. Credential-free software only.\n'
        + 'export const bundleBase64 =\n  "' + base64.b64encode(data).decode() + '";\n'
        + 'export const bundleManifest = {\n'
        + ''.join('  ' + key + ': ' + json.dumps(value) + ',\n' for key, value in sorted(metadata.items()))
        + '} as const;\n')
    (ROOT / 'src/lib/cloudstick/setup-check-data.ts').write_text(
        '// Generated by pi/build_bundle.py.\nexport const setupCheckBase64 =\n  "'
        + base64.b64encode((ROOT / 'pi/setup-check.sh').read_bytes()).decode() + '";\n')
    progress, _ = build(ROOT / 'pi', 'cloudstick-progress')
    (ROOT / 'public/downloads/cloudstick-progress.zip').write_bytes(progress)
    health_data = build_health(ROOT / 'pi')
    (ROOT / 'public/downloads/cloudstick-health.zip').write_bytes(health_data)
    with (ROOT / 'src/lib/cloudstick/bundle-data.ts').open('a') as target:
        target.write('export const healthBase64 =\n  "' + base64.b64encode(health_data).decode() + '";\n')
    print(json.dumps(metadata))


if __name__ == '__main__':
    main()
