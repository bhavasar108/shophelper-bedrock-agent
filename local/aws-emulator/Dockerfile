# AWS Emulator (Phase 1, Step 10). AWS publishes no prebuilt image: this is the Dockerfile from
# the user guide (https://docs.aws.amazon.com/emulator/latest/userguide/getting-started-docker.html).
# On an Arm machine, use aws-emulator-aarch64.rpm instead.
#   docker compose --env-file local/.env -f local/docker-compose.yml --profile emulator build
FROM public.ecr.aws/amazonlinux/amazonlinux:2023-minimal
ADD https://downloads.aws.com/aws-emulator/packages/aws-emulator/LTS/latest/aws-emulator-x86_64.rpm /tmp/aws-emulator.rpm
RUN rpm -i /tmp/aws-emulator.rpm && rm /tmp/aws-emulator.rpm && mkdir -p /home/emulator && chown 1000 /home/emulator
USER 1000
ENV HOME=/home/emulator EMULATOR_BIND_ADDRESS=0.0.0.0
ENTRYPOINT ["aws-emulator"]
