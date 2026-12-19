#!/bin/bash
set -euo pipefail

cd "$BENCH_ROOT"
python -m compileall -q -x '/(\.git|node_modules)/' "$GITHUB_WORKSPACE"
if grep -lr --exclude-dir=.git --exclude-dir=node_modules '^<<<<<<< ' "$GITHUB_WORKSPACE"; then
	echo "Found merge conflicts" >&2
	exit 1
fi

# Check PDFs need wkhtmltopdf with patched Qt.
curl -fsSL --retry 3 https://github.com/wkhtmltopdf/packaging/releases/download/0.12.6.1-3/wkhtmltox_0.12.6.1-3.jammy_amd64.deb -o /tmp/wkhtmltox.deb
echo "4f723b2691ad8638a9df960e0421d346d7315083e3583a334f33362280ddba15  /tmp/wkhtmltox.deb" | sha256sum -c -
apt-get update
apt-get install -y --no-install-recommends libcups2-dev /tmp/wkhtmltox.deb
wkhtmltopdf --version

bench get-app check_run "$GITHUB_WORKSPACE" --skip-assets
bench setup requirements --dev
bench --site test_site set-config allow_tests 1 --parse
bench --site test_site set-config developer_mode 1 --parse
bench --site test_site set-config throttle_user_limit 100 --parse
bench --site test_site set-config host_name http://test_site:8000
bench --site test_site set-config auto_email_id test@example.com
bench --site test_site set-config mail_server smtp.example.com
bench --site test_site set-config mail_login test@example.com
bench --site test_site set-config mail_password test
bench --site test_site install-app check_run
bench --site test_site list-apps
bench --site test_site execute check_run.tests.setup.before_test

# Serve local assets referenced by the PDF renderer.
bench serve --port 8000 --noreload > bench_web.log 2>&1 &
if ! curl -fsS --retry 20 --retry-connrefused --retry-delay 1 http://test_site:8000/api/method/ping; then
	cat bench_web.log >&2
	exit 1
fi
