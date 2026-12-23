{{- define "dozorny.labels" -}}
app.kubernetes.io/name: dozorny
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}

{{- define "dozorny.ollamaLabels" -}}
app.kubernetes.io/name: dozorny-ollama
app.kubernetes.io/instance: {{ .Release.Name }}
{{- end -}}
