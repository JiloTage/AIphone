import models from '../config/models.json';
import delivery from '../config/delivery.json';
import callPrompt from '../prompts/call.txt';
import systemPrompt from '../prompts/system.txt';
import transcriptionPrompt from '../prompts/transcription.txt';
import { handleRequest } from './api.js';

const callInstructions = [
  callPrompt.trim(),
  ...Object.entries(delivery).map(([tag, { when }]) => `[${tag}] ${when}`),
].join('\n');

export default {
  fetch(request, env) {
    return handleRequest(request, env, { models, systemPrompt, transcriptionPrompt, callInstructions, deliveryTags: Object.keys(delivery) });
  },
};
