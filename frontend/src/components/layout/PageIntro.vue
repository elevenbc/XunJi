<script setup lang="ts">
defineProps<{ title: string; subtitle: string }>()
</script>

<template>
  <div class="relative isolate flex min-h-29 items-center overflow-hidden py-6 sm:min-h-34">
    <div class="max-w-[80%] sm:max-w-[64%]">
      <h1 class="text-2xl font-bold tracking-tight sm:text-[30px]">{{ title }}</h1>
      <p class="muted mt-1.5 text-[13px] sm:text-sm">{{ subtitle }}</p>
    </div>
    <!-- A lakeside skyline fades into the canvas, leaving room for the title. -->
    <svg aria-hidden="true" viewBox="0 0 640 138" fill="none"
      class="absolute right-0 bottom-0 -z-10 w-[58%] max-w-[610px] translate-x-1/3 opacity-60 sm:translate-x-0 sm:opacity-100 dark:opacity-70">
      <defs>
        <linearGradient id="mist" x2="0" y2="1">
          <stop stop-color="#58bbaf" stop-opacity=".45"/><stop offset="1" stop-color="#58bbaf" stop-opacity="0"/>
        </linearGradient>
        <g id="pagoda" fill="currentColor">
          <path d="M0 -13L1 -3Q9 3 17 1L13 5H-13L-17 1Q-9 3 -1 -3Z"/>
          <path d="M-10 5H10V13H-10Z" opacity=".8"/>
          <path stroke="var(--canvas)" stroke-width="1.5" d="M-6 7V11M0 7V11M6 7V11"/>
        </g>
      </defs>
      <circle cx="475" cy="57" r="28" fill="#ffbf70" opacity=".75"/>
      <path fill="url(#mist)" d="M12 116Q60 105 117 94T176 76Q209 58 230 73T284 75Q343 40 354 55T412 77Q433 56 453 68T491 64Q540 31 551 55T640 81V125H12Z"/>
      <path fill="url(#mist)" d="M140 124Q195 106 256 77T345 84Q387 94 443 80T507 81Q543 92 599 67L640 76V132H140Z"/>
      <path fill="url(#mist)" d="M240 128Q288 108 311 96T367 86Q410 95 432 99Q502 111 544 88T643 80V138H240Z"/>
      <g color="#328983">
        <use href="#pagoda" transform="translate(551 34) scale(.64)"/>
        <use href="#pagoda" transform="translate(551 42) scale(.74)"/>
        <use href="#pagoda" transform="translate(551 51) scale(.84)"/>
        <use href="#pagoda" transform="translate(551 61) scale(.96)"/>
        <use href="#pagoda" transform="translate(551 72) scale(1.14)"/>
        <path fill="currentColor" opacity=".8" d="M451 108Q497 105 508 95Q515 89 522 92Q525 81 534 85L551 84Q575 76 581 83Q590 76 594 89Q605 85 610 93L641 101V107Z"/>
      </g>
      <g stroke="#459993" stroke-linecap="round">
        <path d="M403 64q5 -2 8 3q2 -7 10 -7m2 -10q3 -1 5 2q1 -4 6 -4"/>
        <path d="M85 116h103m30 6h66m181 -7h86m-33 6h50m-146 6h48m65 -15h72" opacity=".6"/>
        <path stroke-width="2.6" d="M179 111q47 -1 67 -18q28 -21 56 0q24 17 60 18"/>
        <path fill="#459993" d="M199 111Q226 108 248 95Q274 75 301 96Q314 106 343 111H297A23 18 0 0 0 251 111Z"/>
        <path d="M216 106v-6m10 3v-6m10 3v-7m10 1v-6m10 -1v-6m11 3v-6m12 6v-6m12 9v-6m10 13v-6m10 12v-7m10 11v-7m10 10v-6"/>
      </g>
      <path stroke="#0d9488" stroke-width="1.7" stroke-linecap="round" stroke-dasharray="4 6"
        d="M32 96C77 88 109 25 158 39S182 81 163 63S199 10 270 36S344 53 382 31"/>
      <g transform="translate(379 23) rotate(-24)" fill="#0d9488">
        <path d="M0 5L35 7Q40 9 35 11L0 13L-5 3L-1 3L6 8ZM12 7L3 -10H9L27 8ZM12 11L3 28H9L27 10Z"/>
      </g>
    </svg>
  </div>
</template>
