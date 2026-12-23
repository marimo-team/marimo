/* Copyright 2026 Marimo. All rights reserved. */
import { Slider as SliderContract } from "@marimo-team/client/widgets/slider";
import { type JSX, useId, useMemo } from "react";
import { useLocale } from "react-aria";
import { z } from "zod";
import { NumberField } from "@/components/ui/number-field";
import { isStaticNotebook } from "@/core/static/static-state";
import { useInternalStateWithSync } from "@/hooks/useInternalStateWithSync";
import { cn } from "@/utils/cn";
import { Functions } from "@/utils/functions";
import { clamp } from "@/utils/math";
import {
  countFractionDigits,
  fractionDigitsForSlider,
  maxFractionDigitsForSteps,
  prettyScientificNumber,
  roundToFractionDigits,
} from "@/utils/numbers";
import { Slider } from "../../components/ui/slider";
import { WidgetModel } from "../core/WidgetModel";
import type { IPlugin, IPluginProps } from "../types";
import { Labeled } from "./common/labeled";

type T = number;

// DOMStringMap exposes hyphenated wire keys in camel case.
function sliderProps<Fields, Flag>(
  fields: Fields & {
    "show-value": Flag;
    "full-width": Flag;
    "include-input": Flag;
  },
) {
  const {
    "show-value": showValue,
    "full-width": fullWidth,
    "include-input": includeInput,
    ...rest
  } = fields;
  return { ...rest, showValue, fullWidth, includeInput };
}

const sliderData = z.object(sliderProps(SliderContract.config.shape));
type Data = z.output<typeof sliderData>;

export class SliderPlugin implements IPlugin<T, Data> {
  public tagName = "marimo-slider";

  public validator = sliderData.extend({
    initialValue: SliderContract.state.shape.value,
  });

  public render(props: IPluginProps<T, Data>): JSX.Element {
    const id = isStaticNotebook()
      ? undefined
      : props.host.parentElement?.dataset.modelId;
    const slider = (
      <SliderComponent
        {...props.data}
        disabled={Boolean(id) || props.data.disabled}
        value={props.value}
        setValue={id ? Functions.NOOP : props.setValue}
      />
    );
    if (!id) {
      return slider;
    }
    return (
      <WidgetModel key={id} contract={SliderContract} id={id} fallback={slider}>
        {({ config, state, writable, patch }) => (
          <SliderComponent
            {...sliderProps(config)}
            disabled={!writable || config.disabled}
            value={state.value}
            setValue={(value) => patch({ value })}
          />
        )}
      </WidgetModel>
    );
  }
}

interface SliderProps extends Data {
  value: T;
  setValue: (value: T) => void;
}

interface StepsConfig {
  steps: T[];
  fractionDigits: number;
  minValue: number;
  maxValue: number;
  inputStep: number;
  formatOptions: {
    minimumFractionDigits: number;
    maximumFractionDigits: number;
  };
}

// Index of the step whose value is closest to `target`.
function nearestStepIndex(stepValues: T[], target: number): number {
  let bestIndex = 0;
  let bestDistance = Number.POSITIVE_INFINITY;
  for (let i = 0; i < stepValues.length; i++) {
    const distance = Math.abs(stepValues[i] - target);
    if (distance < bestDistance) {
      bestDistance = distance;
      bestIndex = i;
    }
  }
  return bestIndex;
}

// When `steps` are provided, the slider runs in *index* space (start=0,
// stop=len-1, step=1) while the input must display and accept the *actual*
// step values. This config maps the input back into value space.
function computeStepsConfig(steps: T[] | null): StepsConfig | null {
  if (!steps || steps.length === 0) {
    return null;
  }
  const sorted = steps.toSorted((a, b) => a - b);
  // Smallest positive gap between consecutive step values, used as the input's
  // increment/decrement amount. Falls back to 1 when undefined.
  let inputStep = Number.POSITIVE_INFINITY;
  for (let i = 1; i < sorted.length; i++) {
    const gap = sorted[i] - sorted[i - 1];
    if (gap > 0 && gap < inputStep) {
      inputStep = gap;
    }
  }
  if (!Number.isFinite(inputStep) || inputStep <= 0) {
    inputStep = 1;
  }
  const fractionDigits = maxFractionDigitsForSteps(steps, inputStep);
  return {
    steps,
    fractionDigits,
    minValue: roundToFractionDigits(sorted[0], fractionDigits),
    maxValue: roundToFractionDigits(sorted[sorted.length - 1], fractionDigits),
    inputStep: roundToFractionDigits(inputStep, fractionDigits),
    formatOptions: {
      minimumFractionDigits: 0,
      maximumFractionDigits: fractionDigits,
    },
  };
}

const SliderComponent = ({
  label,
  setValue,
  value,
  start,
  stop,
  step,
  steps,
  debounce,
  orientation,
  showValue,
  fullWidth,
  includeInput,
  disabled,
}: SliderProps): JSX.Element => {
  const id = useId();
  const labelId = useId();
  const { locale } = useLocale();
  const isFullWidthHorizontal = fullWidth && orientation === "horizontal";

  const valueMap = (position: number) =>
    steps?.length ? steps[clamp(position, 0, steps.length - 1)] : position;

  const [internalValue, setInternalValue] = useInternalStateWithSync(
    value,
    Object.is,
  );

  const stepsConfig = useMemo(() => computeStepsConfig(steps), [steps]);
  const stepDigits = countFractionDigits(step ?? 0);
  // Keep exact decimals; repeating fractions need only enough digits to distinguish steps.
  const isDecimalStep =
    step != null && roundToFractionDigits(step, stepDigits) === step;
  const fractionDigits =
    step != null && Number.isFinite(step) && step > 0 && !steps?.length
      ? Math.max(
          countFractionDigits(start),
          isDecimalStep ? stepDigits : 2,
          Math.ceil(-Math.log10(step)),
        )
      : fractionDigitsForSlider(step, steps, start, [valueMap(internalValue)]);

  const handleInputChange = (nextValue: number | null | undefined): void => {
    if (stepsConfig) {
      const { steps: stepValues, fractionDigits } = stepsConfig;
      // Cleared input -> reset to the first step.
      if (nextValue == null || Number.isNaN(nextValue)) {
        setInternalValue(0);
        setValue(0);
        return;
      }
      const roundedNext = roundToFractionDigits(nextValue, fractionDigits);
      let index = nearestStepIndex(stepValues, roundedNext);
      // If the nearest step is the current one but the value actually moved
      // (e.g. stepper arrows on non-uniform steps), nudge one index in the
      // direction of travel so the input never gets "stuck". Caveat: a typed
      // value closest to the current step but past it nudges too, so on
      // non-uniform steps typing a nearby number can jump to the adjacent step.
      const currentValue = roundToFractionDigits(
        stepValues[internalValue] ?? stepValues[0],
        fractionDigits,
      );
      if (index === internalValue && roundedNext !== currentValue) {
        index =
          roundedNext > currentValue
            ? Math.min(internalValue + 1, stepValues.length - 1)
            : Math.max(internalValue - 1, 0);
      }
      setInternalValue(index);
      setValue(index);
      return;
    }

    // No steps: the input value is the slider value directly.
    const resolved =
      nextValue == null || Number.isNaN(nextValue) ? Number(start) : nextValue;
    setInternalValue(resolved);
    setValue(resolved);
  };

  const inputProps = stepsConfig
    ? {
        value: roundToFractionDigits(
          valueMap(internalValue),
          stepsConfig.fractionDigits,
        ),
        minValue: stepsConfig.minValue,
        maxValue: stepsConfig.maxValue,
        step: stepsConfig.inputStep,
        formatOptions: stepsConfig.formatOptions,
      }
    : {
        value: valueMap(internalValue),
        minValue: start,
        maxValue: stop,
        step,
      };

  const sliderElement = (
    <Labeled
      label={label}
      controlId={id}
      labelId={labelId}
      align={orientation === "horizontal" ? "left" : "top"}
      fullWidth={fullWidth}
      className={cn(fullWidth && "my-1 w-full")}
    >
      <div
        className={cn(
          "flex items-center gap-2",
          isFullWidthHorizontal && "grid w-full grid-cols-1 gap-y-1",
          isFullWidthHorizontal &&
            includeInput &&
            "grid-cols-[minmax(0,1fr)_auto]",
          orientation === "vertical" &&
            "items-end inline-flex justify-center self-center mx-2",
        )}
      >
        <Slider
          id={id}
          aria-labelledby={label ? labelId : undefined}
          aria-label={label ? undefined : "Slider"}
          className={cn(
            "relative flex items-center select-none",
            !fullWidth && "data-[orientation=horizontal]:w-36 ",
            "data-[orientation=vertical]:h-36",
          )}
          value={[internalValue]}
          min={start}
          max={stop}
          step={step}
          orientation={orientation}
          // Triggered on all value changes
          onValueChange={([nextValue]: number[]) => {
            setInternalValue(nextValue);
            if (!debounce) {
              setValue(nextValue);
            }
          }}
          // Triggered on mouse up
          onValueCommit={([nextValue]: [number]) => {
            if (debounce) {
              setValue(nextValue);
            }
          }}
          valueMap={valueMap} // Pass valueMap to Slider
          maximumFractionDigits={fractionDigits}
          disabled={disabled}
        />
        {showValue && (
          <div
            className={cn(
              "text-xs text-muted-foreground min-w-[16px]",
              isFullWidthHorizontal &&
                "col-span-full row-start-2 min-w-0 max-w-full justify-self-end break-all",
            )}
          >
            {prettyScientificNumber(valueMap(internalValue), {
              locale,
              maximumFractionDigits: fractionDigits,
            })}
          </div>
        )}
        {includeInput && (
          <NumberField
            {...inputProps}
            onChange={handleInputChange}
            className={cn(
              "w-24",
              isFullWidthHorizontal && "col-start-2 row-start-1",
            )}
            aria-label={`${label || "Slider"} value input`}
            isDisabled={disabled}
          />
        )}
      </div>
    </Labeled>
  );

  return sliderElement;
};
