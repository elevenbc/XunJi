<script setup lang="ts">
import { onMounted, ref } from 'vue'
import { X } from 'lucide-vue-next'

defineProps<{ title: string }>()
defineEmits<{ close: [] }>()
const dialog = ref<HTMLDialogElement>()
onMounted(() => dialog.value?.showModal())
</script>

<template>
  <dialog ref="dialog" :aria-label="title" @cancel.prevent="$emit('close')" @click.self="$emit('close')"
    class="fixed inset-y-0 right-0 left-auto m-0 h-dvh max-h-dvh w-full max-w-md bg-(--surface) shadow-2xl backdrop:bg-slate-950/35">
    <section class="flex h-full flex-col">
      <div class="flex items-center justify-between border-b px-5 py-3">
        <h2 class="heading">{{ title }}</h2>
        <button class="icon-btn" title="关闭" @click="$emit('close')"><X :size="18" /></button>
      </div>
      <slot />
    </section>
  </dialog>
</template>

<style scoped>
@media (prefers-reduced-motion: no-preference) {
  dialog[open] { animation: reveal .22s ease-out; }
  @keyframes reveal { from { transform: translateX(100%); } }
}
</style>
