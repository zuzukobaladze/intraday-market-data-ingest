{{/*
The pod template every CronJob and the migrate Job share. Call it with
(dict "root" $ "args" (list ...) "labels" (dict ...)), plus "secretEnv" for a source
whose manifest names a credential variable.
*/}}
{{- define "ingest.pod" -}}
metadata:
  labels:
    app.kubernetes.io/name: ingest
    {{- toYaml .labels | nindent 4 }}
  annotations:
    # Any new image content changes the release, so the migrate hook runs again.
    ingest/image-id: {{ required "image.id is required" .root.Values.image.id | quote }}
spec:
  restartPolicy: Never
  automountServiceAccountToken: false
  securityContext:
    runAsNonRoot: true
    runAsUser: 10001
    runAsGroup: 10001
    seccompProfile:
      type: RuntimeDefault
  containers:
    - name: ingest
      image: {{ printf "%s:%s" .root.Values.image.repository (required "image.tag is required" .root.Values.image.tag) | quote }}
      # make up loads the image into every kind node; nothing is pulled.
      imagePullPolicy: IfNotPresent
      args: {{ toJson .args }}
      env:
        - name: DATABASE_URL
          valueFrom:
            secretKeyRef:
              name: {{ .root.Values.database.secretName | quote }}
              key: uri
        - name: INGEST_RAW_S3_BUCKET
          value: {{ required "s3.bucket is required" .root.Values.s3.bucket | quote }}
        - name: AWS_ENDPOINT_URL_S3
          value: {{ required "s3.endpoint is required" .root.Values.s3.endpoint | quote }}
        # botocore needs a region; the object store ignores it.
        - name: AWS_DEFAULT_REGION
          value: us-east-1
        {{- range list "AWS_ACCESS_KEY_ID" "AWS_SECRET_ACCESS_KEY" }}
        - name: {{ . }}
          valueFrom:
            secretKeyRef:
              name: {{ $.root.Values.s3.secretName | quote }}
              key: {{ . }}
        {{- end }}
        {{- with .secretEnv }}
        # Only this source's own key of the shared Secret; optional, so a source whose
        # key is not set fails its run (exit 3) instead of the pod never starting.
        - name: {{ . }}
          valueFrom:
            secretKeyRef:
              name: {{ $.root.Values.sourceSecretsName | quote }}
              key: {{ . }}
              optional: true
        {{- end }}
      # With the S3 raw store the application writes nothing to disk.
      securityContext:
        allowPrivilegeEscalation: false
        readOnlyRootFilesystem: true
        capabilities:
          drop: ["ALL"]
      resources:
        requests:
          cpu: 50m
          memory: 96Mi
        limits:
          memory: 256Mi
{{- end }}
