{{/* Common labels. Selectors use only the stable pair (app.kubernetes.io/name, instance). */}}
{{- define "promoops.labels" -}}
app.kubernetes.io/part-of: promoops
app.kubernetes.io/managed-by: {{ .Release.Service }}
helm.sh/chart: {{ .Chart.Name }}-{{ .Chart.Version }}
{{- end }}

{{- define "promoops.selector" -}}
app.kubernetes.io/name: {{ .name }}
app.kubernetes.io/instance: {{ .root.Release.Name }}
{{- end }}

{{/* Image reference: a digest wins over a tag, so deployments are immutable (FR-6b-6). */}}
{{- define "promoops.image" -}}
{{- $img := .image -}}
{{- $registry := $img.registry | default .root.Values.global.registry -}}
{{- $repo := ternary (printf "%s/%s" $registry $img.repository) $img.repository (and (ne $registry "") (not $img.external)) -}}
{{- if $img.digest -}}{{ $repo }}@{{ $img.digest }}{{- else -}}{{ $repo }}:{{ $img.tag | default "latest" }}{{- end -}}
{{- end }}

{{/* Restricted pod security context (FR-6b-2); a component may override user/group. */}}
{{- define "promoops.podSecurity" -}}
runAsNonRoot: true
runAsUser: {{ .security.runAsUser }}
runAsGroup: {{ .security.runAsGroup | default .security.runAsUser }}
fsGroup: {{ .security.fsGroup | default (.security.runAsGroup | default .security.runAsUser) }}
seccompProfile:
  type: RuntimeDefault
{{- end }}

{{- define "promoops.containerSecurity" -}}
allowPrivilegeEscalation: false
readOnlyRootFilesystem: {{ if hasKey .security "readOnlyRootFilesystem" }}{{ .security.readOnlyRootFilesystem }}{{ else }}true{{ end }}
capabilities:
  drop: ["ALL"]
{{- end }}

{{/* Environment: shared app settings, plain values, then secret references (never inline secrets). */}}
{{- define "promoops.env" -}}
{{- range $k, $v := .c.env }}
- name: {{ $k }}
  value: {{ $v | toString | quote }}
{{- end }}
{{- range $k, $key := .c.secretEnv }}
- name: {{ $k }}
  valueFrom:
    secretKeyRef:
      name: {{ $.root.Values.global.secretName }}
      key: {{ $key }}
{{- end }}
{{- end }}

{{- define "promoops.probe" -}}
{{- if .httpGet }}
httpGet:
  path: {{ .httpGet.path }}
  port: {{ .httpGet.port }}
{{- else if .exec }}
exec:
  command: {{ toJson .exec }}
{{- else if .tcpPort }}
tcpSocket:
  port: {{ .tcpPort }}
{{- end }}
periodSeconds: {{ .period | default 10 }}
timeoutSeconds: {{ .timeout | default 3 }}
failureThreshold: {{ .failures | default 3 }}
{{- with .initialDelay }}
initialDelaySeconds: {{ . }}
{{- end }}
{{- end }}
