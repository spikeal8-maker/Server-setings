FROM pytorch/pytorch@sha256:7b324d212a4450795b49edba9949b7cdc72429148a64e974334bfe5774d51385
ENV PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /opt/ComfyUI
COPY comfyui-source.tar.gz /tmp/comfyui-source.tar.gz
RUN echo '923ac5b993d1f333141e071e4d7e8a3d2e1322e8f24ede90fa4db2893af84d2e  /tmp/comfyui-source.tar.gz' | sha256sum -c - \
    && tar -xzf /tmp/comfyui-source.tar.gz --strip-components=1 -C /opt/ComfyUI \
    && rm /tmp/comfyui-source.tar.gz \
    && python -m pip freeze | grep -Ei '^(torch|torchvision|torchaudio|nvidia-[^=]+)==' > /tmp/torch-constraints.txt \
    && python -m pip install --no-cache-dir -c /tmp/torch-constraints.txt -r requirements.txt \
    && python -m pip check \
    && python -m pip freeze > /opt/ComfyUI/pip-lock-observed.txt \
    && useradd --uid 10001 --create-home --shell /usr/sbin/nologin comfy
USER 10001:10001
ENV HOME=/home/comfy
ENTRYPOINT ["python","-u","main.py"]
