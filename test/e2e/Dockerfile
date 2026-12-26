# Hermes 1.1.1 with the Hindsight plugin its catalog pins (2.0.0). Only the build needs a network; run the
# container with --network none (see run.sh).
FROM python:3.12-slim AS hindsight

RUN apt-get update \
 && apt-get install -y --no-install-recommends git curl ca-certificates procps xz-utils \
 && rm -rf /var/lib/apt/lists/*

ARG HERMES_COMMIT=4f19896848cf7d09d934ec99c12f1c2e6c7de6ec
RUN curl -fsSL "https://raw.githubusercontent.com/NousResearch/hermes-agent/${HERMES_COMMIT}/scripts/install.sh" -o /tmp/install.sh \
 && bash /tmp/install.sh --commit "${HERMES_COMMIT}" --skip-setup --skip-browser --skip-computer-use

ENV PATH="/root/.local/bin:${PATH}"

# The default profile is the agent with normal settings; the others are named profiles. "other" has another memory provider.
RUN hermes plugins install hindsight --no-enable \
 && for profile in quiet reviewer other; do \
      hermes profile create "$profile" --no-skills || exit 1; \
      provider=hindsight; [ "$profile" != other ] || provider=holographic; \
      hermes -p "$profile" plugins install "$provider" --no-enable || exit 1; \
    done

# Every profile uses the stub model that e2e.py serves on this port. Hermes drops a plugin that needs more than 10 seconds to
# load, which happens when many containers share a machine.
RUN for profile in default quiet reviewer other; do \
      for setting in model.default=stub model.provider=custom model.base_url=http://127.0.0.1:9911/v1 \
                     model.api_key=stub-model-key memory.provider=hindsight plugins.load_timeout_seconds=60; do \
        hermes -p "$profile" config set "${setting%%=*}" "${setting#*=}" || exit 1; \
      done; \
    done \
 && hermes -p other config set memory.provider holographic

COPY plugin.yaml *.py /plugin/
COPY systems /plugin/systems
COPY skills /plugin/skills
RUN cd /plugin && git init -q . && git add -A \
 && git -c user.name=e2e -c user.email=e2e@example.invalid commit -qm plugin \
 && for profile in default quiet reviewer other; do \
      hermes -p "$profile" plugins install file:///plugin --enable || exit 1; \
    done

COPY test/e2e/*.py test/e2e/unit.sh /e2e/
CMD ["python3", "/e2e/e2e.py"]

# The other memory systems, each with a profile of its name, for systems_e2e.py.
FROM hindsight AS systems
COPY test/e2e/stubs /e2e/stubs
RUN cd /e2e && for system in mem0 honcho openviking supermemory; do \
      hermes profile create "$system" --no-skills \
      && hermes -p "$system" plugins install "$system" --no-enable \
      && python3 -c "from stubs.$system import INSTALL; print(INSTALL.replace('{profile_home}', '/root/.hermes/profiles/$system'))" > /tmp/more.sh \
      && bash -e /tmp/more.sh || exit 1; \
      for setting in model.default=stub model.provider=custom model.base_url=http://127.0.0.1:9911/v1 \
                     model.api_key=stub-model-key memory.provider="$system" plugins.load_timeout_seconds=60; do \
        hermes -p "$system" config set "${setting%%=*}" "${setting#*=}" || exit 1; \
      done; \
      hermes -p "$system" plugins install file:///plugin --enable || exit 1; \
    done
CMD ["python3", "/e2e/systems_e2e.py"]
