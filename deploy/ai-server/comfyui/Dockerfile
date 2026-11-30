FROM pytorch/pytorch@sha256:7b324d212a4450795b49edba9949b7cdc72429148a64e974334bfe5774d51385
ENV PYTHONUNBUFFERED=1 PIP_DISABLE_PIP_VERSION_CHECK=1
WORKDIR /opt/ComfyUI
ADD https://codeload.github.com/Comfy-Org/ComfyUI/tar.gz/a277b5bf213e8a44fa34817b7770b54f86ef4cea /tmp/comfyui-source.tar.gz
RUN tar -xzf /tmp/comfyui-source.tar.gz --strip-components=1 -C /opt/ComfyUI \
    && rm /tmp/comfyui-source.tar.gz \
    && python -m pip install --no-cache-dir -r requirements.txt \
    && python -m pip check \
    && python -m pip freeze > /opt/ComfyUI/pip-lock-observed.txt \
    && useradd --uid 10001 --create-home --shell /usr/sbin/nologin comfy
USER 10001:10001
ENV HOME=/home/comfy
ENTRYPOINT ["python","-u","main.py"]
