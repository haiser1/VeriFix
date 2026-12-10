FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    NODE_ENV=test \
    DOTNET_ROOT=/usr/share/dotnet \
    DOTNET_CLI_TELEMETRY_OPTOUT=1 \
    DOTNET_NOLOGO=1

RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        build-essential \
        ca-certificates \
        cargo \
        cmake \
        curl \
        default-jdk-headless \
        elixir \
        golang-go \
        gnupg \
        libicu-dev \
        maven \
        php-cli \
        phpunit \
        rake \
        ruby-full \
        ruby-rspec \
        rustc \
        xz-utils \
    && curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && npm install -g tsx vitest \
    && npm cache clean --force \
    && curl -fsSL https://services.gradle.org/distributions/gradle-8.10.2-bin.zip -o /tmp/gradle.zip \
    && python -c "import zipfile; zipfile.ZipFile('/tmp/gradle.zip').extractall('/opt')" \
    && chmod +x /opt/gradle-8.10.2/bin/gradle \
    && ln -sf /opt/gradle-8.10.2/bin/gradle /usr/local/bin/gradle \
    && rm -f /tmp/gradle.zip \
    && curl -fsSL https://dot.net/v1/dotnet-install.sh -o /tmp/dotnet-install.sh \
    && bash /tmp/dotnet-install.sh --channel 8.0 --install-dir /usr/share/dotnet \
    && ln -sf /usr/share/dotnet/dotnet /usr/local/bin/dotnet \
    && rm -f /tmp/dotnet-install.sh \
    && apt-get purge -y curl gnupg xz-utils \
    && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/* /tmp/dotnet-install.sh \
    && go build std

COPY requirements.txt /tmp/requirements.txt

RUN pip install -r /tmp/requirements.txt \
    && rm -f /tmp/requirements.txt

WORKDIR /workspace

CMD ["python", "-c", "print('verifix sandbox image ready')"]
